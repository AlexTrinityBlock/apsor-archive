"""endpoint-only account assignment and tested AI endpoints

Revision ID: 893be38f6054
Revises: b5d1e9a3c7f2
Create Date: 2026-12-05 18:00:00.000000

An account slot (primary, auxiliary, primary backup, auxiliary backup) now
names an AI endpoint row and nothing else: the model and reasoning effort a
slot sends are always the endpoint's own. The eight per-account override
columns on ``app_user`` (``chat_model``, ``chat_reasoning_effort``,
``aux_model``, ``aux_reasoning_effort`` and the four ``*_backup_*``
equivalents) are dropped, together with their length CHECKs.

``chat_provider_config.verified_at`` records when an endpoint last passed the
connection test that every endpoint save now runs. Existing rows start NULL;
the first assignment that names one probes it once and stamps it.

Before the overrides are dropped the upgrade moves what it can onto the
endpoints and reports everything else through the migration log:

* For each endpoint whose ``reasoning_effort`` is NULL, the explicit efforts
  of the account slots that name it are counted. Primary and primary-backup
  slots vote first; auxiliary slots (including an auxiliary that inherits the
  primary endpoint) vote only when no primary-family slot has an explicit
  effort, because background work usually ran at a lower effort on purpose.
  An empty string is a vote for "omit". The most common value wins; a tie goes
  to the value whose first voter has the lowest account id. When the voters
  disagree the decision is logged. No endpoint is ever created.
* An explicit model override that differs from the endpoint's model is logged
  and dropped: the endpoint's model is used from now on.
* An explicit effort that differs from the endpoint's resulting effort is
  logged and dropped.
* A slot whose endpoint was deleted (row id NULL, model set) was already
  unusable; it is logged and becomes unassigned (an auxiliary slot then
  inherits the primary endpoint).

Downgrade re-adds the eight columns as NULL and drops ``verified_at``. Under
the previous release a NULL model and effort mean "use the endpoint's model and
default effort", which is exactly what the upgraded schema does, so a
downgraded deployment behaves the same. The dropped override values are not
restored; the upgrade log lists every one of them.
"""

import logging
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field

import sqlalchemy as sa

from alembic import op

revision: str = "893be38f6054"
down_revision: str | Sequence[str] | None = "b5d1e9a3c7f2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

logger = logging.getLogger("alembic.runtime.migration")

# (slot, row-id column, model column, effort column)
_SLOTS = (
    ("primary", "chat_provider_config_id", "chat_model", "chat_reasoning_effort"),
    ("auxiliary", "aux_provider_config_id", "aux_model", "aux_reasoning_effort"),
    (
        "primary_backup",
        "chat_backup_provider_config_id",
        "chat_backup_model",
        "chat_backup_reasoning_effort",
    ),
    (
        "auxiliary_backup",
        "aux_backup_provider_config_id",
        "aux_backup_model",
        "aux_backup_reasoning_effort",
    ),
)

# (column, type, CHECK suffix, CHECK clause) restored by the downgrade with
# the exact constraints the previous head had.
_COLUMNS = (
    ("chat_model", 128, "chat_model_length", "chat_model IS NULL OR char_length(chat_model) BETWEEN 1 AND 128"),
    (
        "chat_reasoning_effort",
        32,
        "chat_effort_length",
        "chat_reasoning_effort IS NULL OR char_length(chat_reasoning_effort) BETWEEN 0 AND 32",
    ),
    ("aux_model", 128, "aux_model_length", "aux_model IS NULL OR char_length(aux_model) BETWEEN 1 AND 128"),
    (
        "aux_reasoning_effort",
        32,
        "aux_effort_length",
        "aux_reasoning_effort IS NULL OR char_length(aux_reasoning_effort) BETWEEN 0 AND 32",
    ),
    (
        "chat_backup_model",
        128,
        "chat_backup_model_length",
        "chat_backup_model IS NULL OR char_length(chat_backup_model) BETWEEN 1 AND 128",
    ),
    (
        "chat_backup_reasoning_effort",
        32,
        "chat_backup_effort_length",
        "chat_backup_reasoning_effort IS NULL "
        "OR char_length(chat_backup_reasoning_effort) BETWEEN 0 AND 32",
    ),
    (
        "aux_backup_model",
        128,
        "aux_backup_model_length",
        "aux_backup_model IS NULL OR char_length(aux_backup_model) BETWEEN 1 AND 128",
    ),
    (
        "aux_backup_reasoning_effort",
        32,
        "aux_backup_effort_length",
        "aux_backup_reasoning_effort IS NULL "
        "OR char_length(aux_backup_reasoning_effort) BETWEEN 0 AND 32",
    ),
)

_PRIMARY_FAMILY = frozenset({"primary", "primary_backup"})


@dataclass
class _Votes:
    """Explicit efforts for one endpoint, in account-id order."""

    primary: list[tuple[int, str]] = field(default_factory=list)
    auxiliary: list[tuple[int, str]] = field(default_factory=list)


@dataclass(frozen=True)
class _Slot:
    """One account slot after the previous release's inheritance rules."""

    user_id: int
    slot: str
    row_id: int | None
    model: str | None
    effort: str | None


def _effective_slots(account: sa.Row[tuple[object, ...]]) -> list[_Slot]:
    """Resolve the four slots exactly as the previous release did.

    The auxiliary slot inherited the primary row and model when both auxiliary
    fields were NULL; the auxiliary backup inherited the primary backup when
    the auxiliary slot inherited and both auxiliary backup fields were NULL,
    using the auxiliary backup effort, else the auxiliary effort.
    """
    data = account._mapping
    user_id = int(data["id"])
    slots = [
        _Slot(
            user_id,
            "primary",
            data["chat_provider_config_id"],
            data["chat_model"],
            data["chat_reasoning_effort"],
        ),
        _Slot(
            user_id,
            "primary_backup",
            data["chat_backup_provider_config_id"],
            data["chat_backup_model"],
            data["chat_backup_reasoning_effort"],
        ),
    ]
    aux_inherits = data["aux_provider_config_id"] is None and data["aux_model"] is None
    if aux_inherits:
        slots.append(
            _Slot(
                user_id,
                "auxiliary(inherited)",
                data["chat_provider_config_id"],
                data["chat_model"],
                data["aux_reasoning_effort"],
            )
        )
    else:
        slots.append(
            _Slot(
                user_id,
                "auxiliary",
                data["aux_provider_config_id"],
                data["aux_model"],
                data["aux_reasoning_effort"],
            )
        )
    aux_backup_unset = (
        data["aux_backup_provider_config_id"] is None and data["aux_backup_model"] is None
    )
    if aux_backup_unset and aux_inherits:
        if data["chat_backup_provider_config_id"] is not None or data["chat_backup_model"] is not None:
            inherited_effort = (
                data["aux_backup_reasoning_effort"]
                if data["aux_backup_reasoning_effort"] is not None
                else data["aux_reasoning_effort"]
            )
            slots.append(
                _Slot(
                    user_id,
                    "auxiliary_backup(inherited)",
                    data["chat_backup_provider_config_id"],
                    data["chat_backup_model"],
                    inherited_effort,
                )
            )
    elif not aux_backup_unset:
        slots.append(
            _Slot(
                user_id,
                "auxiliary_backup",
                data["aux_backup_provider_config_id"],
                data["aux_backup_model"],
                data["aux_backup_reasoning_effort"],
            )
        )
    return slots


def _winner(votes: list[tuple[int, str]]) -> tuple[str, Counter[str]]:
    """Return the most common effort; ties go to the lowest first voter id."""
    counts: Counter[str] = Counter(effort for _user, effort in votes)
    first_voter: dict[str, int] = {}
    for user_id, effort in votes:
        first_voter.setdefault(effort, user_id)
    winner = sorted(counts, key=lambda effort: (-counts[effort], first_voter[effort]))[0]
    return winner, counts


def _move_overrides_to_endpoints(bind: sa.engine.Connection) -> None:
    endpoints = {
        int(row.id): row
        for row in bind.execute(
            sa.text(
                "SELECT id, label, provider, model, reasoning_effort "
                "FROM chat_provider_config ORDER BY id"
            )
        )
    }
    accounts = list(
        bind.execute(
            sa.text(
                "SELECT id, " + ", ".join(column for column, *_ in _COLUMNS) + ", "
                "chat_provider_config_id, aux_provider_config_id, "
                "chat_backup_provider_config_id, aux_backup_provider_config_id "
                "FROM app_user ORDER BY id"
            )
        )
    )
    slots = [slot for account in accounts for slot in _effective_slots(account)]

    votes: dict[int, _Votes] = {}
    for slot in slots:
        if slot.row_id is None or slot.effort is None:
            continue
        bucket = votes.setdefault(slot.row_id, _Votes())
        family = bucket.primary if slot.slot in _PRIMARY_FAMILY else bucket.auxiliary
        family.append((slot.user_id, slot.effort.strip()))

    final_effort: dict[int, str | None] = {
        row_id: row.reasoning_effort for row_id, row in endpoints.items()
    }
    for row_id, row in endpoints.items():
        if row.reasoning_effort is not None or row_id not in votes:
            continue
        bucket = votes[row_id]
        ballot, family = (
            (bucket.primary, "primary")
            if bucket.primary
            else (bucket.auxiliary, "auxiliary")
        )
        if not ballot:
            continue
        winner, counts = _winner(ballot)
        tally = ", ".join(
            f"{effort or '(omit)'}={count}" for effort, count in counts.most_common()
        )
        if len(counts) > 1:
            logger.warning(
                "endpoint id=%s label=%r: assigned accounts disagree on the %s effort "
                "(%s); the most common value %r was chosen",
                row_id,
                row.label,
                family,
                tally,
                winner or "(omit)",
            )
        if winner:
            bind.execute(
                sa.text(
                    "UPDATE chat_provider_config SET reasoning_effort = :effort, "
                    "updated_at = now() WHERE id = :row_id"
                ),
                {"effort": winner, "row_id": row_id},
            )
            final_effort[row_id] = winner
            logger.warning(
                "endpoint id=%s label=%r: reasoning_effort set to %r from the %s "
                "slots of its accounts (%s)",
                row_id,
                row.label,
                winner,
                family,
                tally,
            )
        else:
            logger.warning(
                "endpoint id=%s label=%r: accounts mostly omitted the effort (%s); "
                "the endpoint keeps omitting it",
                row_id,
                row.label,
                tally,
            )

    for slot in slots:
        if slot.row_id is None:
            if slot.model is not None:
                logger.warning(
                    "account id=%s slot=%s: its endpoint was deleted earlier (model "
                    "%r); the slot is now unassigned",
                    slot.user_id,
                    slot.slot,
                    slot.model,
                )
            continue
        endpoint = endpoints.get(slot.row_id)
        if endpoint is None:
            continue
        if slot.model is not None and slot.model != endpoint.model:
            logger.warning(
                "account id=%s slot=%s: model override %r differs from endpoint "
                "id=%s model %r; the endpoint's model is used from now on",
                slot.user_id,
                slot.slot,
                slot.model,
                slot.row_id,
                endpoint.model,
            )
        endpoint_effort = final_effort.get(slot.row_id) or ""
        if slot.effort is not None and slot.effort.strip() != endpoint_effort:
            logger.warning(
                "account id=%s slot=%s: effort override %r differs from endpoint "
                "id=%s effort %r; the endpoint's effort is used from now on",
                slot.user_id,
                slot.slot,
                slot.effort or "(omit)",
                slot.row_id,
                endpoint_effort or "(omit)",
            )


def upgrade() -> None:
    op.add_column(
        "chat_provider_config",
        sa.Column("verified_at", sa.DateTime(timezone=True), nullable=True),
    )
    _move_overrides_to_endpoints(op.get_bind())
    for column, _length, suffix, _clause in _COLUMNS:
        op.drop_constraint(op.f(f"ck_app_user_{suffix}"), "app_user", type_="check")
        op.drop_column("app_user", column)


def downgrade() -> None:
    for column, length, suffix, clause in _COLUMNS:
        op.add_column("app_user", sa.Column(column, sa.String(length=length), nullable=True))
        op.create_check_constraint(op.f(f"ck_app_user_{suffix}"), "app_user", clause)
    op.drop_column("chat_provider_config", "verified_at")
