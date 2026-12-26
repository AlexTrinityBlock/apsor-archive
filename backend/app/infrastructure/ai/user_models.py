"""Per-account chat endpoint resolution.

Every account owns two endpoint assignments: a primary for agent chat and an
auxiliary for summaries, memory, ingest extraction, and vision. Each slot may
also name one explicit **backup** endpoint. This module is the only resolver.
It reads the assignment from ``app_user`` (an auth table outside row-level
security), maps a slot to exact ``chat_provider_config`` rows by id, and builds
a generator from those rows alone.

An account stores **endpoint row ids only**. The model and the reasoning
effort a slot sends are always the endpoint row's own ``model`` and
``reasoning_effort`` (NULL omits the field); there is no per-account model or
effort, so changing an endpoint changes every account that names it.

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
* The auxiliary slot inherits the primary endpoint **only** when the auxiliary
  row id is NULL. That is not a provider fallback: the row is still the
  primary endpoint. While the slot inherits and the auxiliary backup row id is
  NULL, it also inherits the primary backup.

A third slot, the **schedule** slot, serves the conversations a daily
schedule owns. It inherits like the auxiliary slot: a NULL schedule row is the
primary endpoint, and while it is, a NULL schedule backup is the primary
backup.

One conversation may also **choose** an endpoint (see
:func:`conversation_assignment`). The choice counts only while it is
selectable for the account (a granted endpoint or one already assigned to a
slot) and usable; otherwise the conversation quietly follows its slot. The
choice replaces the slot's endpoint only; the slot's backup stays behind it.

Deleting an endpoint sets every account slot that names it to NULL (the
foreign key's ``ON DELETE SET NULL``): a primary becomes unassigned, an
auxiliary starts inheriting the primary, and a backup disappears.
"""

import logging
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from typing import Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.infrastructure.ai.deepseek_client import NullTextGenerator
from app.infrastructure.ai.fallbacks import FallbackTextGenerator
from app.infrastructure.ai.runtime import AiRuntime
from app.module.auth.model.auth_model import AccountChatEndpointGrantModel, AppUserModel
from app.module.knowledge.domain.provider_runtime_domain import ProviderConfig
from app.module.knowledge.protocol.text_generator_protocol import TextGeneratorProtocol

logger = logging.getLogger(__name__)

AssignmentSlot = Literal["primary", "auxiliary"]


@dataclass(frozen=True)
class ChatAssignment:
    """The stored assignment columns for one account: endpoint row ids only.

    The two backup ids default to NULL so an assignment without a backup keeps
    its behaviour.
    """

    user_id: int
    provider_config_id: int | None
    aux_provider_config_id: int | None
    compaction_threshold_tokens: int | None
    backup_provider_config_id: int | None = None
    aux_backup_provider_config_id: int | None = None
    schedule_provider_config_id: int | None = None
    schedule_backup_provider_config_id: int | None = None
    # Extra endpoints root lets the account choose per conversation.
    granted_endpoint_ids: frozenset[int] = field(default_factory=frozenset)

    def selectable_endpoint_ids(self) -> frozenset[int]:
        """Every endpoint one of the account's conversations may choose.

        That is each granted endpoint plus each endpoint already assigned to
        one of the account's slots or backups.
        """
        assigned = (
            self.provider_config_id,
            self.aux_provider_config_id,
            self.backup_provider_config_id,
            self.aux_backup_provider_config_id,
            self.schedule_provider_config_id,
            self.schedule_backup_provider_config_id,
        )
        return self.granted_endpoint_ids | {row for row in assigned if row is not None}


@dataclass(frozen=True)
class ConversationRoute:
    """What one conversation adds to the account's assignment.

    ``endpoint_id`` is the conversation's chosen endpoint (NULL follows the
    slot); for a conversation a daily schedule owns it is the schedule's
    chosen endpoint. ``scheduled`` is true when a daily schedule owns it.
    """

    endpoint_id: int | None = None
    scheduled: bool = False


@dataclass(frozen=True)
class SlotValues:
    """One slot's endpoint row id after inheritance.

    ``inherited`` is true when the auxiliary slot (or its backup) stands in for
    the primary's. It is reported so the assignment read surface can emit the
    ``aux_inherited_from_primary`` warning.
    """

    row_id: int | None
    inherited: bool = False

    @property
    def assigned(self) -> bool:
        """Whether the slot names an endpoint."""
        return self.row_id is not None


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
                AppUserModel.aux_provider_config_id,
                AppUserModel.chat_compaction_threshold_tokens,
                AppUserModel.chat_backup_provider_config_id,
                AppUserModel.aux_backup_provider_config_id,
                AppUserModel.schedule_provider_config_id,
                AppUserModel.schedule_backup_provider_config_id,
            ).where(AppUserModel.id == user_id)
        )
    ).one_or_none()
    if row is None:
        return ChatAssignment(
            user_id=user_id,
            provider_config_id=None,
            aux_provider_config_id=None,
            compaction_threshold_tokens=None,
        )
    (
        provider_config_id,
        aux_provider_config_id,
        compaction_threshold_tokens,
        backup_provider_config_id,
        aux_backup_provider_config_id,
        schedule_provider_config_id,
        schedule_backup_provider_config_id,
    ) = row
    # The grants are owner-read and root-write under row-level security; both
    # the owner's session and root's system session can read them.
    granted = (
        await session.scalars(
            select(AccountChatEndpointGrantModel.chat_provider_config_id).where(
                AccountChatEndpointGrantModel.user_id == user_id
            )
        )
    ).all()
    return ChatAssignment(
        user_id=user_id,
        provider_config_id=provider_config_id,
        aux_provider_config_id=aux_provider_config_id,
        compaction_threshold_tokens=compaction_threshold_tokens,
        backup_provider_config_id=backup_provider_config_id,
        aux_backup_provider_config_id=aux_backup_provider_config_id,
        schedule_provider_config_id=schedule_provider_config_id,
        schedule_backup_provider_config_id=schedule_backup_provider_config_id,
        granted_endpoint_ids=frozenset(granted),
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
    """Return one slot's endpoint row id after inheritance.

    The primary slot never inherits. The auxiliary slot inherits the primary
    row id only when ``aux_provider_config_id`` is NULL.
    """
    if slot == "primary":
        return SlotValues(row_id=assignment.provider_config_id)
    if assignment.aux_provider_config_id is None:
        return SlotValues(row_id=assignment.provider_config_id, inherited=True)
    return SlotValues(row_id=assignment.aux_provider_config_id)


def backup_values(assignment: ChatAssignment, slot: AssignmentSlot) -> SlotValues | None:
    """Return one slot's explicit backup after inheritance, or ``None``.

    The primary slot's backup is ``chat_backup_provider_config_id``. The
    auxiliary slot uses ``aux_backup_provider_config_id``, except that an
    auxiliary slot that inherits the primary (auxiliary row NULL) and has no
    backup of its own (auxiliary backup row NULL) inherits the primary backup.
    ``None`` means the slot has no backup.
    """
    if slot == "primary":
        row_id = assignment.backup_provider_config_id
        return None if row_id is None else SlotValues(row_id=row_id)
    aux_row = assignment.aux_backup_provider_config_id
    if aux_row is not None:
        return SlotValues(row_id=aux_row)
    if not slot_values(assignment, "auxiliary").inherited:
        return None
    if assignment.backup_provider_config_id is None:
        return None
    return SlotValues(row_id=assignment.backup_provider_config_id, inherited=True)


def schedule_values(assignment: ChatAssignment) -> tuple[SlotValues, SlotValues | None]:
    """Return the schedule slot and its backup after inheritance.

    A NULL schedule row inherits the primary endpoint. The schedule backup is
    its own row when set; otherwise, while the slot inherits, it is the primary
    backup.
    """
    if assignment.schedule_provider_config_id is None:
        values = SlotValues(row_id=assignment.provider_config_id, inherited=True)
    else:
        values = SlotValues(row_id=assignment.schedule_provider_config_id)
    backup_row = assignment.schedule_backup_provider_config_id
    if backup_row is not None:
        return values, SlotValues(row_id=backup_row)
    if values.inherited and assignment.backup_provider_config_id is not None:
        return values, SlotValues(row_id=assignment.backup_provider_config_id, inherited=True)
    return values, None


def conversation_assignment(
    runtime: AiRuntime,
    assignment: ChatAssignment,
    route: ConversationRoute,
) -> ChatAssignment:
    """Return the assignment whose primary slot serves one conversation.

    The conversation's endpoint comes first, then the schedule slot when a
    schedule owns the conversation, then the primary. A chosen endpoint
    counts only while it is selectable for the account and usable; otherwise
    the conversation follows its slot, so revoking a grant or deactivating an
    endpoint never strands a conversation. The chosen endpoint replaces the
    slot's endpoint only; the slot's backup stays behind it. Only the primary
    pair of the copy changes, so the copy must be used for the conversation's
    chat generator alone.
    """
    if route.scheduled:
        values, backup = schedule_values(assignment)
        primary_row = values.row_id
        backup_row = backup.row_id if backup is not None else None
    else:
        primary_row = assignment.provider_config_id
        backup_row = assignment.backup_provider_config_id
    chosen = route.endpoint_id
    if (
        chosen is not None
        and chosen in assignment.selectable_endpoint_ids()
        and usable_endpoint(runtime, SlotValues(row_id=chosen)) is not None
    ):
        primary_row = chosen
    if (
        primary_row == assignment.provider_config_id
        and backup_row == assignment.backup_provider_config_id
    ):
        return assignment
    return replace(
        assignment,
        provider_config_id=primary_row,
        backup_provider_config_id=backup_row,
        # The copy's primary pair changed; what the account may choose did not.
        granted_endpoint_ids=assignment.selectable_endpoint_ids(),
    )


def usable_endpoint(runtime: AiRuntime, values: SlotValues | None) -> ProviderConfig | None:
    """Return the slot's endpoint with its model and effort, or ``None``.

    Usable means: a row id is assigned, the row is in the runtime chain
    (active), enabled, not ``none``, has a resolved key, and has a model. The
    result is a frozen copy carrying the endpoint's own effort as the effort to
    send; the shared row is never modified.
    """
    if values is None or values.row_id is None:
        return None
    resolved = resolve_endpoint(runtime.chat_chain, values.row_id)
    if (
        resolved is None
        or not resolved.enabled
        or resolved.provider == "none"
        or not resolved.api_key
        or not resolved.model
    ):
        return None
    effort = endpoint_effort(resolved.default_reasoning_effort)
    return resolved.model_copy(update={"reasoning_effort": effort})


def endpoint_effort(value: str | None) -> str | None:
    """Return the effort an endpoint sends, or ``None`` to omit the field."""
    if value is None or not value.strip():
        return None
    return value.strip()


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
    return chain_entry_name(slot, role, config.row_id, config.provider)


def chain_entry_name(
    slot: AssignmentSlot, role: str, row_id: int | None, provider: str | None
) -> str:
    """The ``endpoint_label`` of a row known only by its id and provider."""
    return f"{slot}_{role}:row={row_id}:{provider}"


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
            model="",
            provider="none",
            effort=None,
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
    primary_name = endpoint_label(slot, "primary", primary_config)
    backup_name = endpoint_label(slot, "backup", backup_config)
    chain = FallbackTextGenerator(
        [(primary_name, primary_generator), (backup_name, backup_generator)],
        reporter=getattr(runtime, "reporter", None),
        log_context={"user_id": assignment.user_id, "slot": slot},
        labels={primary_name: primary_config.label, backup_name: backup_config.label},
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


__all__ = [
    "AssignmentSlot",
    "ChatAssignment",
    "ConversationRoute",
    "SlotValues",
    "UserGenerator",
    "backup_values",
    "build_user_text_generator",
    "chain_entry_name",
    "conversation_assignment",
    "endpoint_effort",
    "endpoint_label",
    "load_assignment",
    "resolve_endpoint",
    "schedule_values",
    "slot_endpoints",
    "slot_values",
    "usable_endpoint",
]
