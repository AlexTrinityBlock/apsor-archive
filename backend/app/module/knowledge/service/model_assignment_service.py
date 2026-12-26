"""Assignment reads, writes, the save gate, and endpoint/catalog discovery.

The service is the only place that decides whether an assignment may be saved.
An assignment names AI endpoint rows and nothing else; the model and effort a
slot sends are always the endpoint's own. Every ``PUT`` validates each named
row (it exists, is active, is not ``none``, has a key and a model), the
schedule slot and every granted per-conversation endpoint included.

Each endpoint already passed a connection test when it was saved (an endpoint
save that fails its test is refused), so an assignment save does not probe
again. The one exception is an endpoint saved before that gate existed
(``verified_at`` NULL): it is probed once with its own model and effort, and
``verified_at`` is stamped on success. A failed probe rejects the whole write
with nothing persisted.

Reads are advisory: an inactive or deleted endpoint is reported as
``degraded_reason`` rather than an error, and warnings never block a write. The
budget columns are returned as stored; ``None`` means "inherit the agent
runtime default".
"""

from dataclasses import dataclass
from datetime import datetime
from urllib.parse import urlsplit

from sqlalchemy.ext.asyncio import AsyncSession

from app.infrastructure.ai.model_catalog import (
    MODEL_CATALOG,
    TIER_ORDER,
    ModelPrices,
    spec_for,
)
from app.infrastructure.ai.probe import ProviderProbe
from app.infrastructure.ai.runtime import AiRuntime
from app.infrastructure.ai.user_models import (
    ChatAssignment,
    SlotValues,
    backup_values,
    endpoint_effort,
    resolve_endpoint,
    schedule_values,
    slot_values,
    usable_endpoint,
)
from app.module.auth.exception.domain_error import AccountNotFoundError
from app.module.auth.model.auth_model import AppUserModel
from app.module.knowledge.domain.effort_preset_domain import (
    EFFORT_PRESETS,
    OMIT_DISABLES_THINKING_PROVIDERS,
)
from app.module.knowledge.domain.provider_config_domain import (
    CHAT_TABLE_SPEC,
    default_base_url_for,
)
from app.module.knowledge.domain.provider_runtime_domain import (
    ProviderConfig,
    ProviderDefaults,
    chat_environment_key,
)
from app.module.knowledge.exception.domain_error import (
    InvalidModelAssignmentError,
    ModelProbeFailedError,
)
from app.module.knowledge.model.provider_config_model import ChatProviderConfigModel
from app.module.knowledge.repository.model_assignment_repository import (
    AccountAssignment,
    ModelAssignmentRepository,
)
from app.module.knowledge.schema.model_assignment_schema import (
    ChatEndpointListSchema,
    ChatEndpointSchema,
    EndpointKeySource,
    ModelAssignmentListSchema,
    ModelAssignmentSchema,
    ModelAssignmentUpdateSchema,
    ModelCatalogEntrySchema,
    ModelCatalogListSchema,
    ModelPricingSchema,
    MyModelAssignmentSchema,
    ReasoningEffortPresetListSchema,
    ReasoningEffortPresetSchema,
    SelectableEndpointSchema,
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
        grants = await self.repository.list_grants(account.user_id for account in accounts)
        assignments = [
            self._assignment_from_account_row(account, grants.get(account.user_id, frozenset()))
            for account in accounts
        ]
        chat_rows = await self.repository.get_chat_rows(
            row_id for assignment in assignments for row_id in _slot_row_ids(assignment)
        )
        chain = self._chain_index()
        return ModelAssignmentListSchema(
            items=[
                self._read(
                    assignment=assignment,
                    username=account.username,
                    updated_at=account.updated_at,
                    chat_rows=chat_rows,
                    chain=chain,
                )
                for account, assignment in zip(accounts, assignments, strict=True)
            ]
        )

    async def get_assignment(self, user_id: int) -> ModelAssignmentSchema:
        """Return one account assignment; an unknown account is a 404."""
        account = await self.repository.get_account(user_id)
        if account is None:
            raise AccountNotFoundError(user_id)
        return await self._read_account(account)

    async def get_my_assignment(self, user_id: int) -> MyModelAssignmentSchema:
        """Return the caller's own assignment and the endpoints it may choose.

        Authenticated but not root-only. The grant rows are read in the
        caller's own request transaction, where row-level security shows only
        their own.
        """
        account = await self.repository.get_account(user_id)
        if account is None:
            raise AccountNotFoundError(user_id)
        assignment = await self._load_assignment(account)
        selectable_ids = assignment.selectable_endpoint_ids()
        chat_rows = await self.repository.get_chat_rows(selectable_ids)
        view = self._read(
            assignment=assignment,
            username=account.username,
            updated_at=account.updated_at,
            chat_rows=chat_rows,
            chain=self._chain_index(),
        )
        selectable: list[SelectableEndpointSchema] = []
        for row_id in selectable_ids:
            row = chat_rows.get(row_id)
            config = usable_endpoint(self.runtime, SlotValues(row_id=row_id))
            if row is None or config is None or not row.is_active or not row.model:
                continue
            selectable.append(
                SelectableEndpointSchema(
                    id=row.id,
                    label=row.label or row.provider,
                    model=row.model,
                )
            )
        selectable.sort(key=lambda endpoint: (endpoint.label.casefold(), endpoint.id))
        return MyModelAssignmentSchema(**dict(view), selectable_endpoints=selectable)

    # ------------------------------------------------------------------
    # Writes
    # ------------------------------------------------------------------

    async def update_assignment(
        self,
        user_id: int,
        payload: ModelAssignmentUpdateSchema,
    ) -> ModelAssignmentSchema:
        """Validate every named endpoint, then write every column once.

        Each named row, every granted endpoint included, must be usable. A
        row that was never verified (saved before endpoint saves were tested)
        is probed once with its own model and effort; every other row already
        passed its save-time test, so no probe runs and no provider is
        called. A backup row may equal the slot's primary row. The grant rows
        are replaced in the same transaction, under root's write policy.
        """
        account = await self.repository.lock_account(user_id)
        if account is None:
            raise AccountNotFoundError(user_id)
        requested: list[tuple[str, int | None]] = [
            ("primary", payload.chat_provider_config_id),
            ("auxiliary", payload.aux_provider_config_id),
            ("primary_backup", payload.chat_backup_provider_config_id),
            ("auxiliary_backup", payload.aux_backup_provider_config_id),
            ("schedule", payload.schedule_provider_config_id),
            ("schedule_backup", payload.schedule_backup_provider_config_id),
            *(("granted", row_id) for row_id in payload.granted_endpoint_ids),
        ]
        chat_rows = await self.repository.get_chat_rows(
            row_id for _slot, row_id in requested if row_id is not None
        )
        verified: set[int] = set()
        for slot, row_id in requested:
            if row_id is None:
                continue
            row = self._require_usable_row(chat_rows, row_id, slot)
            self._require_keyed_row(row, slot)
            if not row.model:
                raise InvalidModelAssignmentError(f"{slot}: the selected endpoint has no model.")
            if row.verified_at is not None or row.id in verified:
                continue
            resolved = self._resolve_usable_config(row, slot)
            outcome = await self.probe.probe(
                resolved,
                model=row.model,
                reasoning_effort=endpoint_effort(row.reasoning_effort),
            )
            if not outcome.ok:
                raise ModelProbeFailedError(
                    slot,
                    outcome.detail or "the provider probe failed.",
                )
            await self.repository.mark_verified(row)
            verified.add(row.id)

        await self.repository.write_assignment(
            user_id,
            chat_provider_config_id=payload.chat_provider_config_id,
            aux_provider_config_id=payload.aux_provider_config_id,
            chat_compaction_threshold_tokens=payload.compaction_threshold_tokens,
            chat_backup_provider_config_id=payload.chat_backup_provider_config_id,
            aux_backup_provider_config_id=payload.aux_backup_provider_config_id,
            schedule_provider_config_id=payload.schedule_provider_config_id,
            schedule_backup_provider_config_id=payload.schedule_backup_provider_config_id,
        )
        await self.repository.replace_grants(user_id, payload.granted_endpoint_ids)
        return await self.get_assignment(user_id)

    async def reset_assignment(self, user_id: int) -> ModelAssignmentSchema:
        """Clear every slot, every backup, and every grant."""
        account = await self.repository.lock_account(user_id)
        if account is None:
            raise AccountNotFoundError(user_id)
        await self.repository.write_assignment(
            user_id,
            chat_provider_config_id=None,
            aux_provider_config_id=None,
            chat_compaction_threshold_tokens=None,
        )
        await self.repository.replace_grants(user_id, ())
        return await self.get_assignment(user_id)

    # ------------------------------------------------------------------
    # Endpoint and catalog discovery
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
            verified_at=row.verified_at,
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

    @staticmethod
    def list_reasoning_effort_presets() -> ReasoningEffortPresetListSchema:
        """Return the effort preset catalog in match order."""
        return ReasoningEffortPresetListSchema(
            items=[
                ReasoningEffortPresetSchema(
                    key=preset.key,
                    family=preset.family,
                    providers=list(preset.providers),
                    pattern=preset.pattern,
                    efforts=list(preset.efforts),
                    provider_default=preset.provider_default,
                    recommended=preset.recommended,
                    source_url=preset.source_url,
                )
                for preset in EFFORT_PRESETS
            ],
            omit_disables_thinking=list(OMIT_DISABLES_THINKING_PROVIDERS),
        )

    # ------------------------------------------------------------------
    # Validation helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _require_usable_row(
        chat_rows: dict[int, ChatProviderConfigModel],
        row_id: int,
        slot: str,
    ) -> ChatProviderConfigModel:
        """Validate one endpoint row on every write, probe or not."""
        row = chat_rows.get(row_id)
        if row is None:
            raise InvalidModelAssignmentError(f"{slot}: the selected endpoint no longer exists.")
        if not row.is_active:
            raise InvalidModelAssignmentError(f"{slot}: the selected endpoint is not active.")
        if row.provider == "none":
            raise InvalidModelAssignmentError(f"{slot}: the selected endpoint is disabled.")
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
            raise InvalidModelAssignmentError(f"{slot}: the selected endpoint has no API key.")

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
        return chat_environment_key(self.defaults, provider)

    # ------------------------------------------------------------------
    # Read projection
    # ------------------------------------------------------------------

    async def _load_assignment(self, account: AppUserModel) -> ChatAssignment:
        grants = await self.repository.list_grants([account.id])
        return self._assignment_from_account_model(account, grants.get(account.id, frozenset()))

    async def _read_account(self, account: AppUserModel) -> ModelAssignmentSchema:
        assignment = await self._load_assignment(account)
        chat_rows = await self.repository.get_chat_rows(_slot_row_ids(assignment))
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
        schedule_slot_values, schedule_backup_values = schedule_values(assignment)
        primary = self._slot_view(primary_values, chat_rows, chain)
        auxiliary = self._slot_view(auxiliary_values, chat_rows, chain)
        schedule = self._slot_view(schedule_slot_values, chat_rows, chain)
        has_primary = primary_values.assigned
        has_auxiliary = auxiliary_values.assigned
        has_schedule = schedule_slot_values.assigned

        degraded_reason: str | None = None
        if (
            (has_primary and not primary.usable)
            or (has_auxiliary and not auxiliary.usable)
            or (has_schedule and not schedule.usable)
        ):
            degraded_reason = "provider_inactive"

        warnings: list[str] = []

        def warn(code: str) -> None:
            if code not in warnings:
                warnings.append(code)

        for view in (primary, auxiliary, schedule):
            if view.model is None:
                continue
            spec = spec_for(view.model)
            if spec is None:
                warn("unknown_model")
                continue
            if (
                view.provider != "none"
                and view.provider not in {"openai-compatible", "openai-responses"}
                and view.provider != spec.provider
            ):
                warn("provider_family_mismatch")
        primary_spec = spec_for(primary.model) if primary.model is not None else None
        threshold = assignment.compaction_threshold_tokens
        if primary_spec is not None and threshold is not None:
            # The threshold is the account's one total-context limit, so it is
            # compared with the model's real window from the catalog.
            if threshold >= primary_spec.context_window_tokens:
                warn("threshold_above_window")
            long_prompt = primary_spec.long_prompt_threshold_tokens
            if long_prompt is not None and threshold > long_prompt:
                warn("long_prompt_step")
        if auxiliary_values.inherited and has_primary:
            warn("aux_inherited_from_primary")
        if schedule_slot_values.inherited and has_primary:
            warn("schedule_inherited_from_primary")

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
        schedule_backup = (
            self._slot_view(schedule_backup_values, chat_rows, chain)
            if schedule_backup_values is not None
            else None
        )
        # A backup never degrades the assignment (the primary still serves),
        # but an unusable one is reported so root can fix it.
        for backup_view in (primary_backup, auxiliary_backup, schedule_backup):
            if backup_view is not None and not backup_view.usable:
                warn("backup_unusable")

        return ModelAssignmentSchema(
            user_id=assignment.user_id,
            username=username,
            chat_provider_config_id=assignment.provider_config_id,
            aux_provider_config_id=assignment.aux_provider_config_id,
            chat_backup_provider_config_id=assignment.backup_provider_config_id,
            aux_backup_provider_config_id=assignment.aux_backup_provider_config_id,
            aux_inherited=auxiliary_values.inherited and has_primary,
            aux_backup_inherited=(
                auxiliary_backup_values is not None and auxiliary_backup_values.inherited
            ),
            schedule_provider_config_id=assignment.schedule_provider_config_id,
            schedule_backup_provider_config_id=assignment.schedule_backup_provider_config_id,
            schedule_inherited=schedule_slot_values.inherited and has_primary,
            schedule_backup_inherited=(
                schedule_backup_values is not None and schedule_backup_values.inherited
            ),
            granted_endpoint_ids=sorted(assignment.granted_endpoint_ids),
            chat_compaction_threshold_tokens=assignment.compaction_threshold_tokens,
            chat_provider_label=primary.label,
            aux_provider_label=auxiliary.label,
            chat_backup_provider_label=(
                primary_backup.label if primary_backup is not None else None
            ),
            aux_backup_provider_label=(
                auxiliary_backup.label if auxiliary_backup is not None else None
            ),
            schedule_provider_label=schedule.label,
            schedule_backup_provider_label=(
                schedule_backup.label if schedule_backup is not None else None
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
            effective_schedule_model=schedule.model,
            effective_schedule_provider=schedule.provider,
            effective_schedule_effort=schedule.effort,
            effective_schedule_backup_model=(
                schedule_backup.model if schedule_backup is not None else None
            ),
            effective_schedule_backup_provider=(
                schedule_backup.provider if schedule_backup is not None else None
            ),
            effective_schedule_backup_effort=(
                schedule_backup.effort if schedule_backup is not None else None
            ),
            effective_compaction_threshold_tokens=(assignment.compaction_threshold_tokens),
            chat_tier=primary.tier,
            aux_tier=auxiliary.tier,
            chat_pricing=primary.pricing,
            aux_pricing=auxiliary.pricing,
            source="account" if has_primary or has_auxiliary or has_schedule else "unassigned",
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
            row.provider if row is not None else (config.provider if config is not None else "none")
        )
        label = (row.label or row.provider) if row is not None else None
        model = row.model if row is not None else None
        effort = endpoint_effort(row.reasoning_effort) if row is not None else None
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
            pricing=ModelAssignmentService._pricing(spec.prices if spec is not None else None),
            usable=usable,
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
            config.row_id: config for config in self.runtime.chat_chain if config.row_id is not None
        }

    # ------------------------------------------------------------------
    # Small builders
    # ------------------------------------------------------------------

    @staticmethod
    def _assignment_from_account_model(
        account: AppUserModel,
        granted: frozenset[int],
    ) -> ChatAssignment:
        return ChatAssignment(
            user_id=account.id,
            provider_config_id=account.chat_provider_config_id,
            aux_provider_config_id=account.aux_provider_config_id,
            compaction_threshold_tokens=account.chat_compaction_threshold_tokens,
            backup_provider_config_id=account.chat_backup_provider_config_id,
            aux_backup_provider_config_id=account.aux_backup_provider_config_id,
            schedule_provider_config_id=account.schedule_provider_config_id,
            schedule_backup_provider_config_id=account.schedule_backup_provider_config_id,
            granted_endpoint_ids=granted,
        )

    @staticmethod
    def _assignment_from_account_row(
        row: AccountAssignment,
        granted: frozenset[int],
    ) -> ChatAssignment:
        return ChatAssignment(
            user_id=row.user_id,
            provider_config_id=row.chat_provider_config_id,
            aux_provider_config_id=row.aux_provider_config_id,
            compaction_threshold_tokens=row.chat_compaction_threshold_tokens,
            backup_provider_config_id=row.chat_backup_provider_config_id,
            aux_backup_provider_config_id=row.aux_backup_provider_config_id,
            schedule_provider_config_id=row.schedule_provider_config_id,
            schedule_backup_provider_config_id=row.schedule_backup_provider_config_id,
            granted_endpoint_ids=granted,
        )

    @staticmethod
    def _base_url_host(row: ChatProviderConfigModel) -> str | None:
        if row.provider == "none":
            return None
        base_url = row.base_url or default_base_url_for(CHAT_TABLE_SPEC, row.provider)
        if not base_url:
            return None
        return urlsplit(base_url).hostname


def _slot_row_ids(assignment: ChatAssignment) -> list[int]:
    """Every endpoint id one of the account's slots or backups names."""
    return [
        row_id
        for row_id in (
            assignment.provider_config_id,
            assignment.aux_provider_config_id,
            assignment.backup_provider_config_id,
            assignment.aux_backup_provider_config_id,
            assignment.schedule_provider_config_id,
            assignment.schedule_backup_provider_config_id,
        )
        if row_id is not None
    ]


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


__all__ = ["ModelAssignmentService"]
