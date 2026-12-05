"""Per-account chat endpoint resolution.

Every account owns two endpoint assignments: a primary for agent chat and an
auxiliary for summaries, memory, ingest extraction, and vision. Each slot may
also name one explicit **backup** endpoint. This module is the only resolver.
It reads the assignment from ``app_user`` (an auth table outside row-level
security), maps a slot to exact ``chat_provider_config`` rows by id, and builds
a generator from those rows alone.

Three rules are deliberate:

* There is **no implicit fallback**; the only fallback is the account's
  explicit backup for that slot. A missing, inactive, disabled, or keyless
  endpoint is unusable; ``runtime.chat_config``, the global priority chain, and
  the deployment environment key are never consulted to rescue a user call.
  With no usable endpoint the slot yields :class:`NullTextGenerator`.
* With a usable primary and a usable backup, the slot is a
  :class:`FallbackTextGenerator` over ``[primary, backup]``: a primary
  timeout, transport error, non-2xx status, or malformed/empty response
  switches to the backup immediately, but only before any streamed output
  reached the caller, and never for context-window or output-limit errors
  (the agent compacts or retries those itself). With only one usable endpoint
  the slot is served by that endpoint alone, so an unusable primary with a
  usable backup is served by the backup.
* The auxiliary slot inherits the primary row id and model **only** when both
  auxiliary assignment fields are NULL. That is the Q1 backfill shape, not a
  provider fallback: the row is still the primary endpoint, and the auxiliary
  effort keeps background work cheap. While the slot inherits, and both
  auxiliary backup fields are NULL, it also inherits the primary backup.

Endpoint defaults fill a slot's blanks at call time, keyed on the row id so the
meanings never collide:

* row id NULL and model NULL: unassigned (the auxiliary slot inherits the
  primary, a backup is absent);
* row id set and model NULL: the endpoint row's ``model``;
* row id NULL and model set: the endpoint was deleted, so the slot is broken;
* effort NULL: the endpoint row's default ``reasoning_effort``; the empty
  string omits the field explicitly even when the endpoint has a default.

Deleting an endpoint copies its model into every account slot that inherits
it before the foreign key sets the row id NULL, so a deleted endpoint never
turns an endpoint-default slot into an inheriting or absent one.
"""

import hashlib
import logging
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.infrastructure.ai.deepseek_client import NullTextGenerator
from app.infrastructure.ai.fallbacks import FallbackTextGenerator
from app.infrastructure.ai.runtime import AiRuntime
from app.module.auth.model.auth_model import AppUserModel
from app.module.knowledge.domain.provider_runtime_domain import ProviderConfig
from app.module.knowledge.protocol.text_generator_protocol import TextGeneratorProtocol

logger = logging.getLogger(__name__)

AssignmentSlot = Literal["primary", "auxiliary"]

# No effort is ever forced: NULL or an empty string means "omit the field and
# let the provider default apply", so models without reasoning support work.
DEFAULT_AUXILIARY_EFFORT: str | None = None


@dataclass(frozen=True)
class ChatAssignment:
    """The stored assignment columns for one account.

    The six backup fields default to NULL so an assignment without a backup
    (every account before the backup columns existed) keeps its behaviour.
    """

    user_id: int
    provider_config_id: int | None
    model: str | None
    reasoning_effort: str | None
    aux_provider_config_id: int | None
    aux_model: str | None
    aux_reasoning_effort: str | None
    context_window_tokens: int | None
    compaction_threshold_tokens: int | None
    backup_provider_config_id: int | None = None
    backup_model: str | None = None
    backup_reasoning_effort: str | None = None
    aux_backup_provider_config_id: int | None = None
    aux_backup_model: str | None = None
    aux_backup_reasoning_effort: str | None = None


@dataclass(frozen=True)
class SlotValues:
    """One slot after inheritance, before endpoint defaults are applied.

    ``model`` NULL with a row id means "the endpoint's model"; ``effort`` NULL
    means "the endpoint's default effort" and the empty string means "omit".
    ``inherited`` is true only for the Q1 shape where both auxiliary fields are
    NULL and the primary pair stands in. It is reported so the assignment read
    surface can emit the ``aux_inherited_from_primary`` warning.
    """

    row_id: int | None
    model: str | None
    effort: str | None
    inherited: bool = False

    @property
    def assigned(self) -> bool:
        """Whether the slot names anything (an endpoint or an orphaned model)."""
        return self.row_id is not None or self.model is not None

    @property
    def pair_valid(self) -> bool:
        """False only for a model whose endpoint row was deleted."""
        return self.row_id is not None or self.model is None


def apply_endpoint_defaults(
    values: SlotValues,
    endpoint_model: str | None,
    endpoint_effort: str | None,
) -> tuple[str | None, str | None]:
    """Return the ``(model, effort)`` a slot sends after endpoint defaults.

    The account's explicit model wins, else the endpoint's model. The account's
    explicit effort wins (the empty string meaning "omit"), else the endpoint's
    default effort. The returned effort is ``None`` whenever the field must be
    omitted, so the empty-string marker never reaches a provider client.
    """
    model = values.model if values.model is not None else endpoint_model
    effort = values.effort if values.effort is not None else endpoint_effort
    return (model or None), (effort.strip() if effort and effort.strip() else None)


@dataclass(frozen=True)
class UserGenerator:
    """A generator built for one account slot.

    ``provider`` is ``"none"`` whenever the generator is the null implementation,
    so a caller can distinguish "no working endpoint" from a real provider
    without inspecting the client.
    """

    generator: TextGeneratorProtocol
    model: str
    provider: str
    effort: str | None
    provider_config_id: int | None
    backup_model: str | None = None
    backup_provider: str | None = None
    backup_provider_config_id: int | None = None
    # The generator of the backup endpoint alone, so a caller that derives a
    # new primary client (agent escalation) can keep the same backup behind it.
    backup_generator: TextGeneratorProtocol | None = None


async def load_assignment(session: AsyncSession, user_id: int) -> ChatAssignment:
    """Load both slots and their backups in one SELECT over ``app_user``.

    ``app_user`` has no row-level security, so this read works from the agent's
    system session and from the owner session the knowledge builders already
    hold. The caller supplies the captured ``user_id``; it never comes from a
    request body. A missing account resolves to an unassigned value object
    rather than raising: the user paths treat that exactly like "no model
    assigned", and a deleted account cannot reach them through authentication.
    """
    row = (
        await session.execute(
            select(
                AppUserModel.chat_provider_config_id,
                AppUserModel.chat_model,
                AppUserModel.chat_reasoning_effort,
                AppUserModel.aux_provider_config_id,
                AppUserModel.aux_model,
                AppUserModel.aux_reasoning_effort,
                AppUserModel.chat_context_window_tokens,
                AppUserModel.chat_compaction_threshold_tokens,
                AppUserModel.chat_backup_provider_config_id,
                AppUserModel.chat_backup_model,
                AppUserModel.chat_backup_reasoning_effort,
                AppUserModel.aux_backup_provider_config_id,
                AppUserModel.aux_backup_model,
                AppUserModel.aux_backup_reasoning_effort,
            ).where(AppUserModel.id == user_id)
        )
    ).one_or_none()
    if row is None:
        return ChatAssignment(
            user_id=user_id,
            provider_config_id=None,
            model=None,
            reasoning_effort=None,
            aux_provider_config_id=None,
            aux_model=None,
            aux_reasoning_effort=DEFAULT_AUXILIARY_EFFORT,
            context_window_tokens=None,
            compaction_threshold_tokens=None,
        )
    (
        provider_config_id,
        model,
        reasoning_effort,
        aux_provider_config_id,
        aux_model,
        aux_reasoning_effort,
        context_window_tokens,
        compaction_threshold_tokens,
        backup_provider_config_id,
        backup_model,
        backup_reasoning_effort,
        aux_backup_provider_config_id,
        aux_backup_model,
        aux_backup_reasoning_effort,
    ) = row
    return ChatAssignment(
        user_id=user_id,
        provider_config_id=provider_config_id,
        model=model,
        reasoning_effort=reasoning_effort,
        aux_provider_config_id=aux_provider_config_id,
        aux_model=aux_model,
        aux_reasoning_effort=aux_reasoning_effort,
        context_window_tokens=context_window_tokens,
        compaction_threshold_tokens=compaction_threshold_tokens,
        backup_provider_config_id=backup_provider_config_id,
        backup_model=backup_model,
        backup_reasoning_effort=backup_reasoning_effort,
        aux_backup_provider_config_id=aux_backup_provider_config_id,
        aux_backup_model=aux_backup_model,
        aux_backup_reasoning_effort=aux_backup_reasoning_effort,
    )


def resolve_endpoint(
    chain: Sequence[ProviderConfig],
    row_id: int,
) -> ProviderConfig | None:
    """Return the chain entry whose database row id is ``row_id``.

    ``runtime.chat_chain`` carries active rows in ``(priority, id)`` order.
    Environment and default fallbacks keep ``row_id=None``, so a row-id lookup
    can never match one of them; that is the mechanical guarantee that no
    account is ever served by the deployment key.
    """
    return next((config for config in chain if config.row_id == row_id), None)


def slot_values(assignment: ChatAssignment, slot: AssignmentSlot) -> SlotValues:
    """Return one slot's row id, model, and effort after inheritance.

    The primary slot never inherits. The auxiliary slot inherits the primary row
    id and model only when both ``aux_provider_config_id`` and ``aux_model`` are
    NULL; a NULL row with a non-NULL model means the endpoint row was deleted,
    and the slot is broken rather than inherited. Endpoint defaults are not
    applied here; see :func:`apply_endpoint_defaults`.
    """
    if slot == "primary":
        return SlotValues(
            row_id=assignment.provider_config_id,
            model=assignment.model,
            effort=assignment.reasoning_effort,
        )
    effort = assignment.aux_reasoning_effort
    if assignment.aux_provider_config_id is None and assignment.aux_model is None:
        return SlotValues(
            row_id=assignment.provider_config_id,
            model=assignment.model,
            effort=effort,
            inherited=True,
        )
    return SlotValues(
        row_id=assignment.aux_provider_config_id,
        model=assignment.aux_model,
        effort=effort,
    )


def backup_values(assignment: ChatAssignment, slot: AssignmentSlot) -> SlotValues | None:
    """Return one slot's explicit backup after inheritance, or ``None``.

    The primary slot's backup is the ``chat_backup_*`` triple. The auxiliary
    slot uses its own ``aux_backup_*`` triple, except that an auxiliary slot
    that inherits the primary (both auxiliary fields NULL) and has no backup of
    its own (both auxiliary backup fields NULL) inherits the primary backup
    row and model. An inherited backup keeps the auxiliary backup effort when
    one is stored and otherwise uses the auxiliary effort, exactly like the
    inherited primary. ``None`` means the slot has no backup; a backup whose
    row was deleted (row NULL, model set) is returned so it is reported as
    broken, and resolution then ignores it. A backup with a row id and a NULL
    model uses the endpoint's model.
    """
    if slot == "primary":
        row_id = assignment.backup_provider_config_id
        model = assignment.backup_model
        effort = assignment.backup_reasoning_effort
        if row_id is None and model is None:
            return None
        return SlotValues(row_id=row_id, model=model, effort=effort)
    aux_row = assignment.aux_backup_provider_config_id
    aux_model = assignment.aux_backup_model
    aux_effort = assignment.aux_backup_reasoning_effort
    if aux_row is None and aux_model is None:
        if not slot_values(assignment, "auxiliary").inherited:
            return None
        if assignment.backup_provider_config_id is None and assignment.backup_model is None:
            return None
        return SlotValues(
            row_id=assignment.backup_provider_config_id,
            model=assignment.backup_model,
            effort=aux_effort if aux_effort is not None else assignment.aux_reasoning_effort,
            inherited=True,
        )
    return SlotValues(row_id=aux_row, model=aux_model, effort=aux_effort)


def usable_endpoint(runtime: AiRuntime, values: SlotValues | None) -> ProviderConfig | None:
    """Return the slot's endpoint with its model and effort, or ``None``.

    Usable means: a row id is assigned, the row is in the runtime chain
    (active), enabled, not ``none``, has a resolved key, and the slot resolves
    to a model (its own or the endpoint's). The result is a frozen copy
    carrying the resolved model and effort after endpoint defaults; the shared
    row is never modified.
    """
    if values is None or values.row_id is None:
        return None
    resolved = resolve_endpoint(runtime.chat_chain, values.row_id)
    if (
        resolved is None
        or not resolved.enabled
        or resolved.provider == "none"
        or not resolved.api_key
    ):
        return None
    model, effort = apply_endpoint_defaults(
        values, resolved.model, resolved.default_reasoning_effort
    )
    if not model:
        return None
    return resolved.model_copy(update={"model": model, "reasoning_effort": effort})


def slot_endpoints(
    runtime: AiRuntime,
    assignment: ChatAssignment,
    *,
    slot: AssignmentSlot,
) -> list[ProviderConfig]:
    """Return the slot's usable endpoints in failover order (primary, backup)."""
    endpoints = [
        usable_endpoint(runtime, slot_values(assignment, slot)),
        usable_endpoint(runtime, backup_values(assignment, slot)),
    ]
    return [endpoint for endpoint in endpoints if endpoint is not None]


def endpoint_label(slot: AssignmentSlot, role: str, config: ProviderConfig) -> str:
    """Name one chain entry for logs and notices: slot, role, row, provider."""
    return f"{slot}_{role}:row={config.row_id}:{config.provider}"


def build_user_text_generator(
    runtime: AiRuntime,
    assignment: ChatAssignment,
    *,
    slot: AssignmentSlot,
) -> UserGenerator:
    """Build the generator for one slot, its backup chain, or a null generator.

    Endpoints are resolved strictly by row id from the runtime chain. With a
    usable primary and a usable backup the result is a
    :class:`FallbackTextGenerator` that reports the primary's model, provider,
    and row id; with exactly one usable endpoint it is that endpoint's client;
    with none it is :class:`NullTextGenerator`. The code never tries a row the
    account did not name and never falls back to ``runtime.chat_config``.
    """
    values = slot_values(assignment, slot)
    backup = backup_values(assignment, slot)
    primary_config = usable_endpoint(runtime, values)
    backup_config = usable_endpoint(runtime, backup)
    if primary_config is None and backup_config is None:
        return UserGenerator(
            generator=NullTextGenerator(),
            model=values.model or "",
            provider="none",
            effort=values.effort or None,
            provider_config_id=values.row_id,
        )
    if primary_config is None:
        assert backup_config is not None and backup is not None
        logger.warning(
            "account primary endpoint unusable; serving the backup user_id=%s "
            "slot=%s primary_row=%s backup_row=%s",
            assignment.user_id,
            slot,
            values.row_id if values.row_id is not None else "-",
            backup_config.row_id,
        )
        return UserGenerator(
            generator=runtime.builder.build_text_generator(backup_config),
            model=backup_config.model or "",
            provider=backup_config.provider,
            effort=backup_config.reasoning_effort,
            provider_config_id=backup_config.row_id,
        )
    primary_generator = runtime.builder.build_text_generator(primary_config)
    if backup_config is None:
        return UserGenerator(
            generator=primary_generator,
            model=primary_config.model or "",
            provider=primary_config.provider,
            effort=primary_config.reasoning_effort,
            provider_config_id=values.row_id,
        )
    backup_generator = runtime.builder.build_text_generator(backup_config)
    chain = FallbackTextGenerator(
        [
            (endpoint_label(slot, "primary", primary_config), primary_generator),
            (endpoint_label(slot, "backup", backup_config), backup_generator),
        ],
        reporter=getattr(runtime, "reporter", None),
        log_context={"user_id": assignment.user_id, "slot": slot},
    )
    return UserGenerator(
        generator=chain,
        model=primary_config.model or "",
        provider=primary_config.provider,
        effort=primary_config.reasoning_effort,
        provider_config_id=values.row_id,
        backup_model=backup_config.model,
        backup_provider=backup_config.provider,
        backup_provider_config_id=backup_config.row_id,
        backup_generator=backup_generator,
    )


def assignment_fingerprint(
    row: ProviderConfig,
    model: str,
    effort: str | None,
    *,
    api_key_ciphertext: str = "",
) -> str:
    """Hash the parts of a slot that change the wire connection.

    One value per line, in order: the endpoint row id, provider, base URL,
    ``sha256(api_key_ciphertext or "")``, model, and effort. ``label``,
    ``priority``, ``is_active``, ``updated_at``, ``max_output_tokens``, and the
    budget columns are excluded because they do not change the connection.

    ``ProviderConfig`` carries the **decrypted** key, never the stored
    ciphertext, so callers that hold the database row must pass
    ``api_key_ciphertext=row.api_key_ciphertext or ""``. The assignment save
    gate does exactly that on both the stored and the incoming side, which keeps
    the comparison consistent and makes a rotated key visible in the computed
    value instead of hashing the plaintext. No fingerprint is persisted, so the
    gate compares two values computed from the current rows; a key-only rotation
    therefore does not by itself force a re-probe, and the provider dialog's own
    Test covers that rotation. The default hashes the empty string and therefore
    describes a keyless endpoint; the plaintext key is never hashed, returned, or
    logged.
    """
    parts = (
        "" if row.row_id is None else str(row.row_id),
        row.provider,
        row.base_url or "",
        hashlib.sha256(api_key_ciphertext.encode("utf-8")).hexdigest(),
        model,
        effort or "",
    )
    return hashlib.sha256("\n".join(parts).encode("utf-8")).hexdigest()


__all__ = [
    "DEFAULT_AUXILIARY_EFFORT",
    "AssignmentSlot",
    "ChatAssignment",
    "SlotValues",
    "UserGenerator",
    "apply_endpoint_defaults",
    "assignment_fingerprint",
    "backup_values",
    "build_user_text_generator",
    "endpoint_label",
    "load_assignment",
    "resolve_endpoint",
    "slot_endpoints",
    "slot_values",
    "usable_endpoint",
]
