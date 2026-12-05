"""Schema guards for account endpoint assignments and agent output caps.

The disposable test database is already at ``head``; these tests exercise the
constraints and defaults directly. Upgrade and downgrade
are validated separately with the Alembic CLI and are not repeated here.
"""

from typing import Any

import pytest
from sqlalchemy import Engine, text
from sqlalchemy.exc import IntegrityError

from app.module.agent.domain.agent_domain import (
    COMPACTION_MAX_OUTPUT_TOKENS,
    DEFAULT_COMPACTION_PROMPT,
)


def _insert_account(engine: Engine, **values: Any) -> int:
    """Insert one account as the owning login and return its id."""
    payload: dict[str, Any] = {
        "username": "schema-user",
        "password_hash": "not-a-real-password-hash",
        **values,
    }
    columns = ", ".join(payload)
    placeholders = ", ".join(f":{name}" for name in payload)
    with engine.begin() as connection:
        return int(
            connection.execute(
                text(
                    f"INSERT INTO app_user ({columns}, created_at, updated_at) "
                    f"VALUES ({placeholders}, now(), now()) RETURNING id"
                ),
                payload,
            ).scalar_one()
        )


def _insert_chat_provider(
    engine: Engine,
    *,
    provider: str = "deepseek",
    model: str = "deepseek-flash",
    priority: int = 0,
    is_active: bool = False,
    **values: Any,
) -> int:
    """Insert one chat endpoint row as the owning login and return its id."""
    payload: dict[str, Any] = {
        "provider": provider,
        "label": provider,
        "model": model,
        "priority": priority,
        "is_active": is_active,
        **values,
    }
    columns = ", ".join(payload)
    placeholders = ", ".join(f":{name}" for name in payload)
    with engine.begin() as connection:
        return int(
            connection.execute(
                text(
                    f"INSERT INTO chat_provider_config ({columns}) "
                    f"VALUES ({placeholders}) RETURNING id"
                ),
                payload,
            ).scalar_one()
        )


def test_accounts_store_endpoint_ids_only(owner_engine: Engine) -> None:
    """The per-account model and effort override columns no longer exist."""
    with owner_engine.connect() as connection:
        columns = set(
            connection.execute(
                text(
                    "SELECT column_name FROM information_schema.columns "
                    "WHERE table_name = 'app_user'"
                )
            ).scalars()
        )
    assert {
        "chat_provider_config_id",
        "aux_provider_config_id",
        "chat_backup_provider_config_id",
        "aux_backup_provider_config_id",
    } <= columns
    for slot in ("chat", "aux", "chat_backup", "aux_backup"):
        assert f"{slot}_model" not in columns
        assert f"{slot}_reasoning_effort" not in columns


def test_compaction_threshold_must_be_below_context_window(owner_engine: Engine) -> None:
    user_id = _insert_account(
        owner_engine,
        chat_context_window_tokens=8000,
        chat_compaction_threshold_tokens=7000,
    )

    with pytest.raises(IntegrityError) as error:
        with owner_engine.begin() as connection:
            connection.execute(
                text(
                    "UPDATE app_user SET chat_compaction_threshold_tokens = :threshold "
                    "WHERE id = :user_id"
                ),
                {"threshold": 8000, "user_id": user_id},
            )

    assert "ck_app_user_chat_context_order" in str(error.value)


def test_deleting_a_chat_provider_nulls_both_assignment_columns(
    owner_engine: Engine,
) -> None:
    primary_id = _insert_chat_provider(owner_engine, model="primary-model")
    aux_id = _insert_chat_provider(owner_engine, model="aux-model", priority=1)
    user_id = _insert_account(
        owner_engine,
        chat_provider_config_id=primary_id,
        aux_provider_config_id=aux_id,
    )

    with owner_engine.begin() as connection:
        connection.execute(
            text("DELETE FROM chat_provider_config WHERE id = :provider_id"),
            {"provider_id": primary_id},
        )
        connection.execute(
            text("DELETE FROM chat_provider_config WHERE id = :provider_id"),
            {"provider_id": aux_id},
        )
        row = connection.execute(
            text(
                "SELECT chat_provider_config_id, aux_provider_config_id "
                "FROM app_user WHERE id = :user_id"
            ),
            {"user_id": user_id},
        ).one()

    assert tuple(row) == (None, None)


def test_chat_provider_accepts_anthropic_and_rejects_unknown_providers(
    owner_engine: Engine,
) -> None:
    anthropic_id = _insert_chat_provider(
        owner_engine,
        provider="anthropic",
        model="claude-haiku-5-5",
        max_output_tokens=8192,
    )
    assert anthropic_id > 0

    with pytest.raises(IntegrityError) as error:
        _insert_chat_provider(
            owner_engine,
            provider="gemini",
            model="gemini-pro",
        )

    assert "ck_chat_provider_config_provider_valid" in str(error.value)


def test_agent_config_has_the_new_columns_with_defaults(owner_engine: Engine) -> None:
    with owner_engine.begin() as connection:
        connection.execute(text("INSERT INTO agent_config (id) VALUES (1)"))
        row = (
            connection.execute(
                text(
                    "SELECT model_escalation_enabled, compaction_prompt, "
                    "compaction_max_output_tokens, agent_max_output_tokens "
                    "FROM agent_config WHERE id = 1"
                )
            )
            .mappings()
            .one()
        )

    assert row["model_escalation_enabled"] is True
    assert row["compaction_prompt"] == DEFAULT_COMPACTION_PROMPT
    assert "{max_output_tokens}" in row["compaction_prompt"]
    assert row["compaction_max_output_tokens"] == COMPACTION_MAX_OUTPUT_TOKENS
    assert COMPACTION_MAX_OUTPUT_TOKENS == 2600
    assert row["agent_max_output_tokens"] == 64000
