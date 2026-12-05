"""Assignment reads, writes, probe gating, and endpoint/catalog discovery.

The service is the only place that decides whether an assignment may be saved.
It validates every named endpoint row on every ``PUT`` (both slots and any
backup: active, non-``none``, keyed), compares a connection fingerprint per
slot and per backup, probes only the connections whose fingerprint changed, and
writes every assignment column once after every changed connection succeeds. A
failed probe rejects the whole write with nothing persisted.

Reads are advisory: an inactive or deleted endpoint is reported as
``degraded_reason`` rather than an error, and warnings never block a write. The
budget columns are returned as stored; ``None`` means "inherit the agent
runtime default".

A slot's model and effort may be NULL, meaning "use the endpoint's default".
Fingerprints, probes, and the ``effective_*`` read fields always use the
resolved values (see :func:`apply_endpoint_defaults`), so switching a slot from
an explicit model to the identical endpoint default is not a change.
"""

from dataclasses import dataclass
from datetime import datetime
from urllib.parse import urlsplit

from sqlalchemy.ext.asyncio import AsyncSession

from app.infrastructure.ai.deepseek_client import effort_unsupported
from app.infrastructure.ai.model_catalog import (
    MODEL_CATALOG,
    TIER_ORDER,
    ModelPrices,
    spec_for,
)
from app.infrastructure.ai.probe import ProbeOutcome, ProviderProbe
from app.infrastructure.ai.runtime import AiRuntime
from app.infrastructure.ai.user_models import (
    DEFAULT_AUXILIARY_EFFORT,
    ChatAssignment,
    SlotValues,
    apply_endpoint_defaults,
    assignment_fingerprint,
    backup_values,
    resolve_endpoint,
    slot_values,
)
from app.module.auth.exception.domain_error import AccountNotFoundError
from app.module.auth.model.auth_model import AppUserModel
from app.module.knowledge.domain.provider_config_domain import (
    CHAT_TABLE_SPEC,
    default_base_url_for,
)
from app.module.knowledge.domain.provider_runtime_domain import ProviderConfig, ProviderDefaults
from app.module.knowledge.exception.domain_error import (
    InvalidModelAssignmentError,
    ModelProbeFailedError,
    ProviderNotFoundError,
)
from app.module.knowledge.model.provider_config_model import ChatProviderConfigModel
from app.module.knowledge.repository.model_assignment_repository import (
    AccountAssignment,
    ModelAssignmentRepository,
)
from app.module.knowledge.schema.model_assignment_schema import (
    ChatEndpointListSchema,
    ChatEndpointProbeResultSchema,
    ChatEndpointProbeSchema,
    ChatEndpointSchema,
    EndpointKeySource,
    ModelAssignmentListSchema,
    ModelAssignmentSchema,
    ModelAssignmentUpdateSchema,
    ModelCatalogEntrySchema,
    ModelCatalogListSchema,
    ModelPricingSchema,
)


class ModelAssignmentService:
    """Coordinate one assignment request over one database session."""

    def __init__(
        self,
        *,
        session: AsyncSession,
        repository: ModelAssignmentRepository,
        runtime: AiRuntime,
        defaults: ProviderDefaults,
        probe: ProviderProbe,
    ) -> None:
        self.session = session
        self.repository = repository
        self.runtime = runtime
        self.defaults = defaults
        self.probe = probe

    # ------------------------------------------------------------------
    # Reads
    # ------------------------------------------------------------------

    async def list_assignments(self) -> ModelAssignmentListSchema:
        """Return every account and its assignment in one query."""
        accounts = await self.repository.list_account_assignments()
        row_ids = {
            row_id
            for account in accounts
            for row_id in (
                account.chat_provider_config_id,
                account.aux_provider_config_id,
                account.chat_backup_provider_config_id,
                account.aux_backup_provider_config_id,
            )
            if row_id is not None
        }
        chat_rows = await self.repository.get_chat_rows(row_ids)
        chain = self._chain_index()
        return ModelAssignmentListSchema(
            items=[
                self._read(
                    assignment=self._assignment_from_account_row(account),
                    username=account.username,
                    updated_at=account.updated_at,
                    chat_rows=chat_rows,
                    chain=chain,
                )
                for account in accounts
            ]
        )

    async def get_assignment(self, user_id: int) -> ModelAssignmentSchema:
        """Return one account assignment; an unknown account is a 404."""
        account = await self.repository.get_account(user_id)
        if account is None:
            raise AccountNotFoundError(user_id)
        return await self._read_account(account)

    async def get_my_assignment(self, user_id: int) -> ModelAssignmentSchema:
        """Return the caller's own assignment; authenticated but not root-only."""
        return await self.get_assignment(user_id)

    # ------------------------------------------------------------------
    # Writes
    # ------------------------------------------------------------------

    async def update_assignment(
        self,
        user_id: int,
        payload: ModelAssignmentUpdateSchema,
    ) -> ModelAssignmentSchema:
        """Validate, probe changed connections, then write every column once.

        A connection is one slot's primary or one slot's backup. Each backup is
        optional; when named, its row is validated and, if its fingerprint
        changed, probed exactly like a primary. The backup row may equal the
        slot's primary row (a different model on the same endpoint).
        """
        account = await self.repository.lock_account(user_id)
        if account is None:
            raise AccountNotFoundError(user_id)
        self._validate_budget_pair(payload)
        self._validate_backup_pair(
            payload.chat_backup_provider_config_id,
            payload.chat_backup_model,
            "primary_backup",
        )
        self._validate_backup_pair(
            payload.aux_backup_provider_config_id,
            payload.aux_backup_model,
            "auxiliary_backup",
        )

        stored = self._assignment_from_account_model(account)
        stored_connections: dict[str, SlotValues | None] = {
            "primary": slot_values(stored, "primary"),
            "auxiliary": slot_values(stored, "auxiliary"),
            "primary_backup": backup_values(stored, "primary"),
            "auxiliary_backup": backup_values(stored, "auxiliary"),
        }
        requested: list[tuple[str, int | None, str | None, str | None]] = [
            (
                "primary",
                payload.chat_provider_config_id,
                payload.chat_model,
                payload.chat_reasoning_effort,
            ),
            (
                "auxiliary",
                payload.aux_provider_config_id,
                payload.aux_model,
                payload.aux_reasoning_effort,
            ),
            (
                "primary_backup",
                payload.chat_backup_provider_config_id,
                payload.chat_backup_model,
                payload.chat_backup_reasoning_effort,
            ),
            (
                "auxiliary_backup",
                payload.aux_backup_provider_config_id,
                payload.aux_backup_model,
                payload.aux_backup_reasoning_effort,
            ),
        ]
        stored_ids = {
            values.row_id
            for values in stored_connections.values()
            if values is not None and values.row_id is not None
        }
        chat_rows = await self.repository.get_chat_rows(
            stored_ids | {row_id for _slot, row_id, _m, _e in requested if row_id is not None}
        )

        # (slot, row, model, effort, changed) for every named connection, with
        # the endpoint's defaults applied to an unset model or effort.
        connections: list[tuple[str, ChatProviderConfigModel, str, str | None, bool]] = []
        for slot, row_id, requested_model, requested_effort in requested:
            if row_id is None:
                continue
            row = self._require_usable_row(chat_rows, row_id, slot)
            self._require_keyed_row(row, slot)
            model, effort = self._resolve_values(
                SlotValues(row_id=row_id, model=requested_model, effort=requested_effort),
                row,
            )
            if model is None:
                raise InvalidModelAssignmentError(
                    f"{slot}: the selected endpoint has no default model; name one."
                )
            stored_values = stored_connections[slot]
            stored_fingerprint = (
                self._stored_fingerprint(stored_values, chat_rows)
                if stored_values is not None
                else None
            )
            changed = self._fingerprint(row, model, effort) != stored_fingerprint
            connections.append((slot, row, model, effort, changed))

        # A shared endpoint with the same model and effort is one connection,
        # so it is tested once even when several slots changed.
        probed: dict[tuple[int, str, str | None], ProbeOutcome] = {}
        # A connection whose model rejected ``reasoning_effort`` during the
        # probe is stored without it, so it never fails on that parameter.
        dropped_effort: set[str] = set()
        for slot, row, model, effort, changed in connections:
            if not changed:
                continue
            probe_key = (row.id, model, effort)
            outcome = probed.get(probe_key)
            resolved = self._resolve_usable_config(row, slot)
            if outcome is None:
                outcome = await self.probe.probe(
                    resolved,
                    model=model,
                    reasoning_effort=effort,
                )
                probed[probe_key] = outcome
            if not outcome.ok:
                raise ModelProbeFailedError(
                    slot,
                    outcome.detail or "the provider probe failed.",
                )
            if effort and effort_unsupported(resolved.base_url or "", model):
                dropped_effort.add(slot)

        def effort_for(slot: str, effort: str | None) -> str | None:
            # The empty string is the explicit "omit", so a dropped effort is
            # not replaced by the endpoint's default (the rejected value).
            return "" if slot in dropped_effort else effort

        await self.repository.write_assignment(
            user_id,
            chat_provider_config_id=payload.chat_provider_config_id,
            chat_model=payload.chat_model,
            chat_reasoning_effort=effort_for("primary", payload.chat_reasoning_effort),
            aux_provider_config_id=payload.aux_provider_config_id,
            aux_model=payload.aux_model,
            aux_reasoning_effort=effort_for("auxiliary", payload.aux_reasoning_effort),
            chat_context_window_tokens=payload.context_window_tokens,
            chat_compaction_threshold_tokens=payload.compaction_threshold_tokens,
            chat_backup_provider_config_id=payload.chat_backup_provider_config_id,
            chat_backup_model=payload.chat_backup_model,
            chat_backup_reasoning_effort=(
                effort_for("primary_backup", payload.chat_backup_reasoning_effort)
                if payload.chat_backup_provider_config_id is not None
                else None
            ),
            aux_backup_provider_config_id=payload.aux_backup_provider_config_id,
            aux_backup_model=payload.aux_backup_model,
            aux_backup_reasoning_effort=(
                effort_for("auxiliary_backup", payload.aux_backup_reasoning_effort)
                if payload.aux_backup_provider_config_id is not None
                else None
            ),
        )
        return await self.get_assignment(user_id)

    async def reset_assignment(self, user_id: int) -> ModelAssignmentSchema:
        """Clear both assignments and both backups."""
        account = await self.repository.lock_account(user_id)
        if account is None:
            raise AccountNotFoundError(user_id)
        await self.repository.write_assignment(
            user_id,
            chat_provider_config_id=None,
            chat_model=None,
            chat_reasoning_effort=None,
            aux_provider_config_id=None,
            aux_model=None,
            aux_reasoning_effort=DEFAULT_AUXILIARY_EFFORT,
            chat_context_window_tokens=None,
            chat_compaction_threshold_tokens=None,
        )
        return await self.get_assignment(user_id)

    # ------------------------------------------------------------------
    # Endpoint discovery and probing
    # ------------------------------------------------------------------

    async def list_chat_endpoints(self) -> ChatEndpointListSchema:
        """Return saved chat rows with a host name only, never a full URL or key."""
        rows = await self.repository.list_chat_rows()
        return ChatEndpointListSchema(items=[self._endpoint_schema(row) for row in rows])

    def _endpoint_schema(self, row: ChatProviderConfigModel) -> ChatEndpointSchema:
        key_source = self._key_source(row)
        return ChatEndpointSchema(
            id=row.id,
            label=row.label or row.provider,
            provider=row.provider,
            model=row.model,
            base_url_host=self._base_url_host(row),
            configured=row.provider != "none" and key_source != "none",
            key_source=key_source,
            is_active=row.is_active,
            priority=row.priority,
            max_output_tokens=row.max_output_tokens,
            reasoning_effort=row.reasoning_effort,
            model_version=row.model_version,
        )

    async def list_chat_models(self) -> ModelCatalogListSchema:
        """Return the advisory catalog in escalation order."""
        specs = sorted(
            MODEL_CATALOG.values(),
            key=lambda spec: (
                TIER_ORDER.index(spec.tier) if spec.tier is not None else len(TIER_ORDER),
                spec.model,
            ),
        )
        return ModelCatalogListSchema(
            items=[
                ModelCatalogEntrySchema(
                    model=spec.model,
                    display_name=spec.display_name,
                    provider=spec.provider,
                    tier=spec.tier,
                    context_window_tokens=spec.context_window_tokens,
                    max_output_tokens=spec.max_output_tokens,
                    supports_tools=spec.supports_tools,
                    supports_vision=spec.supports_vision,
                    pricing=self._pricing(spec.prices),
                    suggested_compaction_tokens=spec.suggested_compaction_tokens,
                    status=spec.status,
                    replacement_model=spec.replacement_model,
                )
                for spec in specs
            ]
        )

    async def probe_chat_endpoint(
        self,
        provider_config_id: int,
        payload: ChatEndpointProbeSchema,
    ) -> ChatEndpointProbeResultSchema:
        """Test one candidate model/effort and never write anything.

        An unknown row is a 404 because the caller addressed something that does
        not exist. Every other unusable state and every provider failure returns
        HTTP 200 with ``ok=false`` so the dialog can render the reason.
        """
        row = (await self.repository.get_chat_rows({provider_config_id})).get(
            provider_config_id
        )
        if row is None:
            raise ProviderNotFoundError(provider_config_id)
        if not row.is_active:
            return self._probe_failure("the endpoint is not active.")
        if row.provider == "none":
            return self._probe_failure("the endpoint is disabled.")
        if self._key_source(row) == "none":
            return self._probe_failure("the endpoint has no API key.")
        resolved = resolve_endpoint(self.runtime.chat_chain, provider_config_id)
        if (
            resolved is None
            or not resolved.enabled
            or resolved.provider == "none"
            or not resolved.api_key
        ):
            return self._probe_failure("the endpoint has no usable API key.")
        outcome = await self.probe.probe(
            resolved,
            model=payload.model,
            reasoning_effort=payload.reasoning_effort,
        )
        return ChatEndpointProbeResultSchema(
            ok=outcome.ok,
            latency_ms=outcome.latency_ms,
            resolved_model=outcome.resolved_model,
            usage=outcome.usage,
            detail=outcome.detail,
        )

    # ------------------------------------------------------------------
    # Validation helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _validate_budget_pair(payload: ModelAssignmentUpdateSchema) -> None:
        """Enforce ``threshold < window`` when both are explicit.

        When only the threshold is stored, the comparison is against the
        inherited global window, which lives in the agent slice; the agent
        runtime reports that combination as ``invalid_threshold`` instead of
        rewriting the operator's value here.
        """
        threshold = payload.compaction_threshold_tokens
        window = payload.context_window_tokens
        if threshold is not None and window is not None and threshold >= window:
            raise InvalidModelAssignmentError(
                "compaction_threshold_tokens must be less than context_window_tokens."
            )

    @staticmethod
    def _validate_backup_pair(row_id: int | None, model: str | None, slot: str) -> None:
        """A backup model needs an endpoint; an endpoint alone uses its model."""
        if row_id is None and model is not None:
            raise InvalidModelAssignmentError(
                f"{slot}: a backup model needs an endpoint."
            )

    @staticmethod
    def _require_usable_row(
        chat_rows: dict[int, ChatProviderConfigModel],
        row_id: int,
        slot: str,
    ) -> ChatProviderConfigModel:
        """Validate one endpoint row on every write, probe or not."""
        row = chat_rows.get(row_id)
        if row is None:
            raise InvalidModelAssignmentError(
                f"{slot}: the selected endpoint no longer exists."
            )
        if not row.is_active:
            raise InvalidModelAssignmentError(
                f"{slot}: the selected endpoint is not active."
            )
        if row.provider == "none":
            raise InvalidModelAssignmentError(
                f"{slot}: the selected endpoint is disabled."
            )
        return row

    def _require_keyed_row(
        self,
        row: ChatProviderConfigModel,
        slot: str,
    ) -> None:
        """Reject a row without a database or provider-scoped environment key.

        This check runs on every ``PUT`` for both slots, including a budget-only
        save where no probe is needed. A corrupt ciphertext is only detectable by
        a probe, so a changed slot additionally resolves its key from the
        runtime chain before testing.
        """
        if self._key_source(row) == "none":
            raise InvalidModelAssignmentError(
                f"{slot}: the selected endpoint has no API key."
            )

    def _resolve_usable_config(
        self,
        row: ChatProviderConfigModel,
        slot: str,
    ) -> ProviderConfig:
        """Return the runtime config that carries this row's resolved key."""
        resolved = resolve_endpoint(self.runtime.chat_chain, row.id)
        if (
            resolved is None
            or not resolved.enabled
            or resolved.provider == "none"
            or not resolved.api_key
        ):
            raise InvalidModelAssignmentError(
                f"{slot}: the selected endpoint has no usable API key."
            )
        return resolved

    def _key_source(self, row: ChatProviderConfigModel) -> EndpointKeySource:
        """Report where this row's key would come from, matching ``AiRuntime``."""
        if row.api_key_ciphertext:
            return "database"
        if self._environment_key(row.provider):
            return "environment"
        return "none"

    def _environment_key(self, provider: str) -> str | None:
        """Provider-scoped chat fallback; never a cross-provider key."""
        if provider == "anthropic":
            return self.defaults.anthropic_api_key
        if provider == "deepseek":
            return self.defaults.deepseek_api_key
        return None

    # ------------------------------------------------------------------
    # Fingerprints
    # ------------------------------------------------------------------

    def _fingerprint(
        self,
        row: ChatProviderConfigModel,
        model: str,
        effort: str | None,
    ) -> str:
        """Hash one candidate connection using the stored ciphertext."""
        return assignment_fingerprint(
            self._fingerprint_config(row),
            model,
            effort,
            api_key_ciphertext=row.api_key_ciphertext or "",
        )

    def _stored_fingerprint(
        self,
        values: SlotValues,
        chat_rows: dict[int, ChatProviderConfigModel],
    ) -> str | None:
        """Return the stored slot fingerprint, or ``None`` when it cannot exist."""
        if values.row_id is None:
            return None
        row = chat_rows.get(values.row_id)
        if row is None:
            return None
        model, effort = self._resolve_values(values, row)
        if model is None:
            return None
        return self._fingerprint(row, model, effort)

    @staticmethod
    def _resolve_values(
        values: SlotValues,
        row: ChatProviderConfigModel,
    ) -> tuple[str | None, str | None]:
        """Apply one endpoint row's default model and effort to a slot."""
        return apply_endpoint_defaults(values, row.model, row.reasoning_effort)

    @staticmethod
    def _fingerprint_config(row: ChatProviderConfigModel) -> ProviderConfig:
        """Project the identity fields a fingerprint needs; no key is carried."""
        return ProviderConfig(
            capability="chat",
            provider=row.provider,
            label=row.label or row.provider,
            model=row.model,
            base_url=row.base_url,
            api_key=None,
            dimension=None,
            enabled=row.is_active,
            source="database",
            row_id=row.id,
        )

    # ------------------------------------------------------------------
    # Read projection
    # ------------------------------------------------------------------

    async def _read_account(self, account: AppUserModel) -> ModelAssignmentSchema:
        assignment = self._assignment_from_account_model(account)
        chat_rows = await self.repository.get_chat_rows(
            row_id
            for row_id in (
                assignment.provider_config_id,
                assignment.aux_provider_config_id,
                assignment.backup_provider_config_id,
                assignment.aux_backup_provider_config_id,
            )
            if row_id is not None
        )
        return self._read(
            assignment=assignment,
            username=account.username,
            updated_at=account.updated_at,
            chat_rows=chat_rows,
            chain=self._chain_index(),
        )

    def _read(
        self,
        *,
        assignment: ChatAssignment,
        username: str,
        updated_at: datetime,
        chat_rows: dict[int, ChatProviderConfigModel],
        chain: dict[int, ProviderConfig],
    ) -> ModelAssignmentSchema:
        """Project one stored assignment into stored, effective, and warning fields."""
        primary_values = slot_values(assignment, "primary")
        auxiliary_values = slot_values(assignment, "auxiliary")
        primary = self._slot_view(primary_values, chat_rows, chain)
        auxiliary = self._slot_view(auxiliary_values, chat_rows, chain)
        has_primary = primary_values.assigned
        has_auxiliary = auxiliary_values.assigned

        degraded_reason: str | None = None
        if not primary.pair_valid:
            degraded_reason = "no_active_provider"
        elif has_primary and not primary.usable:
            degraded_reason = "provider_inactive"
        if not auxiliary.pair_valid:
            degraded_reason = degraded_reason or "aux_no_active_provider"
        elif (
            has_auxiliary
            and not auxiliary.usable
            and degraded_reason is None
        ):
            degraded_reason = "provider_inactive"

        warnings: list[str] = []

        def warn(code: str) -> None:
            if code not in warnings:
                warnings.append(code)

        for view in (primary, auxiliary):
            if view.model is None:
                continue
            spec = spec_for(view.model)
            if spec is None:
                warn("unknown_model")
                continue
            if (
                view.provider != "none"
                and view.provider != "openai-compatible"
                and view.provider != spec.provider
            ):
                warn("provider_family_mismatch")
        primary_spec = spec_for(primary.model) if primary.model is not None else None
        if primary_spec is not None and assignment.context_window_tokens is not None:
            if assignment.context_window_tokens > primary_spec.context_window_tokens:
                warn("window_above_catalog")
            threshold = primary_spec.long_prompt_threshold_tokens
            if threshold is not None and assignment.context_window_tokens > threshold:
                warn("long_prompt_step")
        if auxiliary_values.inherited and has_primary:
            warn("aux_inherited_from_primary")

        primary_backup_values = backup_values(assignment, "primary")
        auxiliary_backup_values = backup_values(assignment, "auxiliary")
        primary_backup = (
            self._slot_view(primary_backup_values, chat_rows, chain)
            if primary_backup_values is not None
            else None
        )
        auxiliary_backup = (
            self._slot_view(auxiliary_backup_values, chat_rows, chain)
            if auxiliary_backup_values is not None
            else None
        )
        # A backup never degrades the assignment (the primary still serves),
        # but an unusable one is reported so root can fix it.
        for backup_view in (primary_backup, auxiliary_backup):
            if backup_view is not None and (
                not backup_view.pair_valid or not backup_view.usable
            ):
                warn("backup_unusable")

        return ModelAssignmentSchema(
            user_id=assignment.user_id,
            username=username,
            chat_provider_config_id=assignment.provider_config_id,
            chat_model=assignment.model,
            chat_reasoning_effort=assignment.reasoning_effort,
            aux_provider_config_id=assignment.aux_provider_config_id,
            aux_model=assignment.aux_model,
            aux_reasoning_effort=assignment.aux_reasoning_effort,
            chat_context_window_tokens=assignment.context_window_tokens,
            chat_compaction_threshold_tokens=assignment.compaction_threshold_tokens,
            chat_backup_provider_config_id=assignment.backup_provider_config_id,
            chat_backup_model=assignment.backup_model,
            chat_backup_reasoning_effort=assignment.backup_reasoning_effort,
            aux_backup_provider_config_id=assignment.aux_backup_provider_config_id,
            aux_backup_model=assignment.aux_backup_model,
            aux_backup_reasoning_effort=assignment.aux_backup_reasoning_effort,
            chat_provider_label=primary.label,
            aux_provider_label=auxiliary.label,
            chat_backup_provider_label=(
                primary_backup.label if primary_backup is not None else None
            ),
            aux_backup_provider_label=(
                auxiliary_backup.label if auxiliary_backup is not None else None
            ),
            effective_chat_backup_model=(
                primary_backup.model if primary_backup is not None else None
            ),
            effective_chat_backup_provider=(
                primary_backup.provider if primary_backup is not None else None
            ),
            effective_chat_backup_effort=(
                primary_backup.effort if primary_backup is not None else None
            ),
            effective_aux_backup_model=(
                auxiliary_backup.model if auxiliary_backup is not None else None
            ),
            effective_aux_backup_provider=(
                auxiliary_backup.provider if auxiliary_backup is not None else None
            ),
            effective_aux_backup_effort=(
                auxiliary_backup.effort if auxiliary_backup is not None else None
            ),
            effective_chat_model=primary.model,
            effective_chat_provider=primary.provider,
            effective_chat_effort=primary.effort,
            effective_aux_model=auxiliary.model,
            effective_aux_provider=auxiliary.provider,
            effective_aux_effort=auxiliary.effort,
            effective_context_window_tokens=assignment.context_window_tokens,
            effective_compaction_threshold_tokens=(
                assignment.compaction_threshold_tokens
            ),
            chat_tier=primary.tier,
            aux_tier=auxiliary.tier,
            chat_pricing=primary.pricing,
            aux_pricing=auxiliary.pricing,
            source="account" if has_primary or has_auxiliary else "unassigned",
            degraded_reason=degraded_reason,
            warnings=warnings,
            updated_at=updated_at,
        )

    @staticmethod
    def _slot_view(
        values: SlotValues,
        chat_rows: dict[int, ChatProviderConfigModel],
        chain: dict[int, ProviderConfig],
    ) -> "_SlotView":
        row = chat_rows.get(values.row_id) if values.row_id is not None else None
        config = chain.get(values.row_id) if values.row_id is not None else None
        provider = (
            row.provider
            if row is not None
            else (config.provider if config is not None else "none")
        )
        label = (row.label or row.provider) if row is not None else None
        if row is not None:
            model, effort = ModelAssignmentService._resolve_values(values, row)
        else:
            model, effort = apply_endpoint_defaults(values, None, None)
        spec = spec_for(model) if model is not None else None
        usable = (
            config is not None
            and config.enabled
            and config.provider != "none"
            and bool(config.api_key)
        )
        return _SlotView(
            row_id=values.row_id,
            model=model,
            effort=effort,
            provider=provider,
            label=label,
            tier=spec.tier if spec is not None else None,
            pricing=ModelAssignmentService._pricing(
                spec.prices if spec is not None else None
            ),
            usable=usable,
            pair_valid=values.pair_valid,
        )

    @staticmethod
    def _pricing(prices: ModelPrices | None) -> ModelPricingSchema | None:
        if prices is None:
            return None
        return ModelPricingSchema(
            input=float(prices.input),
            output=float(prices.output),
            cache_write=float(prices.cache_write),
            cache_read=float(prices.cache_read),
        )

    def _chain_index(self) -> dict[int, ProviderConfig]:
        return {
            config.row_id: config
            for config in self.runtime.chat_chain
            if config.row_id is not None
        }

    # ------------------------------------------------------------------
    # Small builders
    # ------------------------------------------------------------------

    @staticmethod
    def _assignment_from_account_model(account: AppUserModel) -> ChatAssignment:
        return ChatAssignment(
            user_id=account.id,
            provider_config_id=account.chat_provider_config_id,
            model=account.chat_model,
            reasoning_effort=account.chat_reasoning_effort,
            aux_provider_config_id=account.aux_provider_config_id,
            aux_model=account.aux_model,
            aux_reasoning_effort=account.aux_reasoning_effort,
            context_window_tokens=account.chat_context_window_tokens,
            compaction_threshold_tokens=account.chat_compaction_threshold_tokens,
            backup_provider_config_id=account.chat_backup_provider_config_id,
            backup_model=account.chat_backup_model,
            backup_reasoning_effort=account.chat_backup_reasoning_effort,
            aux_backup_provider_config_id=account.aux_backup_provider_config_id,
            aux_backup_model=account.aux_backup_model,
            aux_backup_reasoning_effort=account.aux_backup_reasoning_effort,
        )

    @staticmethod
    def _assignment_from_account_row(row: AccountAssignment) -> ChatAssignment:
        return ChatAssignment(
            user_id=row.user_id,
            provider_config_id=row.chat_provider_config_id,
            model=row.chat_model,
            reasoning_effort=row.chat_reasoning_effort,
            aux_provider_config_id=row.aux_provider_config_id,
            aux_model=row.aux_model,
            aux_reasoning_effort=row.aux_reasoning_effort,
            context_window_tokens=row.chat_context_window_tokens,
            compaction_threshold_tokens=row.chat_compaction_threshold_tokens,
            backup_provider_config_id=row.chat_backup_provider_config_id,
            backup_model=row.chat_backup_model,
            backup_reasoning_effort=row.chat_backup_reasoning_effort,
            aux_backup_provider_config_id=row.aux_backup_provider_config_id,
            aux_backup_model=row.aux_backup_model,
            aux_backup_reasoning_effort=row.aux_backup_reasoning_effort,
        )

    @staticmethod
    def _base_url_host(row: ChatProviderConfigModel) -> str | None:
        if row.provider == "none":
            return None
        base_url = row.base_url or default_base_url_for(CHAT_TABLE_SPEC, row.provider)
        if not base_url:
            return None
        return urlsplit(base_url).hostname

    @staticmethod
    def _probe_failure(detail: str) -> ChatEndpointProbeResultSchema:
        return ChatEndpointProbeResultSchema(
            ok=False,
            latency_ms=0,
            resolved_model=None,
            usage={},
            detail=detail,
        )


@dataclass(frozen=True)
class _SlotView:
    """Resolved view of one slot for the read projection."""

    row_id: int | None
    model: str | None
    effort: str | None
    provider: str
    label: str | None
    tier: str | None
    pricing: ModelPricingSchema | None
    usable: bool
    pair_valid: bool


__all__ = ["ModelAssignmentService"]
