"""chat endpoint model defaults: reasoning effort, model version, named endpoints

Revision ID: ab899b4b0a17
Revises: c7e2a9d4f1b8
Create Date: 2026-12-05 10:00:00.000000

A chat endpoint row (``chat_provider_config``) already stores its model. It now
also stores the parameters an account assignment needs, so nobody has to
remember them when assigning the endpoint:

* ``reasoning_effort`` -- the endpoint's default effort (free text, 1..32
  characters, NULL means "omit the field").
* ``model_version`` -- an optional free-text note (1..64 characters) such as a
  dated snapshot or a vendor release name. It is shown to root and never sent
  to a provider.

``label`` becomes the endpoint's required display name. A blank label is
backfilled with the provider id and a CHECK keeps it non-blank.

Account assignment columns on ``app_user`` change meaning, not shape:

* a NULL ``*_model`` beside a non-NULL ``*_provider_config_id`` now means
  "use the endpoint's model" (it used to be an invalid pair);
* a NULL ``*_reasoning_effort`` now means "use the endpoint's default effort";
  the empty string means "omit the field" explicitly, so the four effort
  length CHECKs relax from ``1..32`` to ``0..32``.

No account row changes on upgrade. Every existing endpoint starts with a NULL
default effort, so an account whose effort is NULL keeps omitting it, and every
existing account keeps its explicit model.

Downgrade restores the old meaning exactly: endpoint defaults are copied into
every account column that inherits them (model and effort), an explicit empty
effort becomes NULL (the old "omit"), and then the new columns and CHECKs are
dropped.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "ab899b4b0a17"
down_revision: str | Sequence[str] | None = "c7e2a9d4f1b8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLE = "chat_provider_config"

# (row-id column, model column, effort column, effort CHECK suffix)
_SLOTS = (
    ("chat_provider_config_id", "chat_model", "chat_reasoning_effort", "chat_effort_length"),
    ("aux_provider_config_id", "aux_model", "aux_reasoning_effort", "aux_effort_length"),
    (
        "chat_backup_provider_config_id",
        "chat_backup_model",
        "chat_backup_reasoning_effort",
        "chat_backup_effort_length",
    ),
    (
        "aux_backup_provider_config_id",
        "aux_backup_model",
        "aux_backup_reasoning_effort",
        "aux_backup_effort_length",
    ),
)


def _effort_check(column: str, minimum: int) -> str:
    return f"{column} IS NULL OR char_length({column}) BETWEEN {minimum} AND 32"


def _as_root() -> None:
    """The provider tables force row-level security; writes need the root role."""
    op.execute("SELECT set_config('app.user_role', 'root', true)")


def upgrade() -> None:
    op.add_column(_TABLE, sa.Column("reasoning_effort", sa.String(length=32), nullable=True))
    op.add_column(_TABLE, sa.Column("model_version", sa.String(length=64), nullable=True))
    op.create_check_constraint(
        op.f(f"ck_{_TABLE}_reasoning_effort_length"),
        _TABLE,
        "reasoning_effort IS NULL OR char_length(reasoning_effort) BETWEEN 1 AND 32",
    )
    op.create_check_constraint(
        op.f(f"ck_{_TABLE}_model_version_length"),
        _TABLE,
        "model_version IS NULL OR char_length(model_version) BETWEEN 1 AND 64",
    )
    _as_root()
    op.execute(f"UPDATE {_TABLE} SET label = provider WHERE btrim(label) = ''")
    op.create_check_constraint(
        op.f(f"ck_{_TABLE}_label_required"),
        _TABLE,
        "char_length(btrim(label)) >= 1",
    )
    for _row, _model, effort, suffix in _SLOTS:
        op.drop_constraint(op.f(f"ck_app_user_{suffix}"), "app_user", type_="check")
        op.create_check_constraint(
            op.f(f"ck_app_user_{suffix}"), "app_user", _effort_check(effort, 0)
        )


def downgrade() -> None:
    _as_root()
    # An auxiliary slot that inherits the primary endpoint (both auxiliary
    # fields NULL) with a NULL effort used the primary endpoint's default.
    op.execute(
        f"""
        UPDATE app_user AS account
        SET aux_reasoning_effort = endpoint.reasoning_effort
        FROM {_TABLE} AS endpoint
        WHERE account.aux_provider_config_id IS NULL
          AND account.aux_model IS NULL
          AND account.aux_reasoning_effort IS NULL
          AND account.chat_provider_config_id = endpoint.id
        """
    )
    for row, model, effort, suffix in _SLOTS:
        # Materialize the endpoint defaults so the old "explicit values only"
        # meaning resolves to the same connection.
        op.execute(
            f"""
            UPDATE app_user AS account
            SET {model} = COALESCE(account.{model}, endpoint.model),
                {effort} = CASE
                    WHEN account.{effort} IS NULL THEN endpoint.reasoning_effort
                    ELSE account.{effort}
                END
            FROM {_TABLE} AS endpoint
            WHERE account.{row} = endpoint.id
            """
        )
        op.execute(f"UPDATE app_user SET {effort} = NULL WHERE {effort} = ''")
        op.drop_constraint(op.f(f"ck_app_user_{suffix}"), "app_user", type_="check")
        op.create_check_constraint(
            op.f(f"ck_app_user_{suffix}"), "app_user", _effort_check(effort, 1)
        )
    op.drop_constraint(op.f(f"ck_{_TABLE}_label_required"), _TABLE, type_="check")
    op.drop_constraint(op.f(f"ck_{_TABLE}_model_version_length"), _TABLE, type_="check")
    op.drop_constraint(op.f(f"ck_{_TABLE}_reasoning_effort_length"), _TABLE, type_="check")
    op.drop_column(_TABLE, "model_version")
    op.drop_column(_TABLE, "reasoning_effort")
