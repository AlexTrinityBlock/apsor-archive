"""The bundled local embedding row is seeded once, and only when nothing embeds.

Models are chosen only on provider rows, so startup adds an active row for the
bundled ``embedding`` service when no embedding row is active and none points at
that service. Every test here is offline: the seeded row is never called.
"""

import asyncio
import re
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text

from app.infrastructure.ai.provider_factory import (
    ProviderFactory,
    provider_defaults_from_settings,
)
from app.infrastructure.ai.runtime import AiRuntime
from app.infrastructure.config.settings import Settings
from app.infrastructure.database.session import Database
from app.infrastructure.security.secret_cipher import SecretCipher
from app.main import create_app
from app.module.knowledge.dependencies import reload_ai_runtime, seed_bundled_embedding
from app.module.knowledge.domain.bundled_embedding_domain import BUNDLED_EMBEDDING
from tests.conftest import TEST_DATABASE_URL

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]


def _run[T](work: Callable[[Database], Awaitable[T]]) -> T:
    async def run() -> T:
        database = Database(TEST_DATABASE_URL)
        try:
            return await work(database)
        finally:
            await database.dispose()

    return asyncio.run(run())


def _seed() -> bool:
    return _run(lambda database: seed_bundled_embedding(database.session_factory))


def _rows(engine: Engine) -> list[dict[str, Any]]:
    with engine.connect() as connection:
        result = connection.execute(
            text(
                "SELECT provider, label, model, base_url, dimension, is_active, priority, "
                "api_key_ciphertext, api_key_hint FROM embedding_provider_config ORDER BY id"
            )
        )
        return [dict(row._mapping) for row in result]


def _insert(engine: Engine, **values: Any) -> None:
    row = {
        "provider": "openai",
        "label": "OpenAI",
        "model": "text-embedding-3-small",
        "base_url": "https://api.openai.com/v1",
        "dimension": 1536,
        "is_active": False,
        "priority": 0,
        **values,
    }
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO embedding_provider_config "
                "(provider, label, model, base_url, dimension, is_active, priority) "
                "VALUES (:provider, :label, :model, :base_url, :dimension, :is_active, :priority)"
            ),
            row,
        )


def test_an_empty_table_gets_one_active_bundled_row_and_a_second_start_adds_none(
    owner_engine: Engine,
) -> None:
    assert _seed() is True
    assert _seed() is False

    assert _rows(owner_engine) == [
        {
            "provider": "openai-compatible",
            "label": "Bundled local model",
            "model": "blink-multilingual-64M",
            "base_url": "http://embedding:8000/v1",
            "dimension": 256,
            "is_active": True,
            "priority": 0,
            "api_key_ciphertext": None,
            "api_key_hint": None,
        }
    ]


def test_an_active_row_is_left_alone(owner_engine: Engine) -> None:
    _insert(owner_engine, is_active=True)

    assert _seed() is False
    assert [row["model"] for row in _rows(owner_engine)] == ["text-embedding-3-small"]


def test_only_inactive_rows_still_get_the_bundled_row(owner_engine: Engine) -> None:
    # The live shape before this change: one saved, inactive OpenAI row while
    # the Compose environment ran blink. The seed keeps the archive on blink.
    _insert(owner_engine, is_active=False)

    assert _seed() is True
    rows = _rows(owner_engine)
    assert [(row["model"], row["is_active"]) for row in rows] == [
        ("text-embedding-3-small", False),
        ("blink-multilingual-64M", True),
    ]


def test_a_deactivated_bundled_row_is_not_seeded_again(owner_engine: Engine) -> None:
    _insert(
        owner_engine,
        provider="openai-compatible",
        model="blink-multilingual-64M",
        base_url="http://embedding:8000/v1/",
        dimension=256,
        is_active=False,
    )

    assert _seed() is False
    assert len(_rows(owner_engine)) == 1


def test_concurrent_starts_add_exactly_one_row(owner_engine: Engine) -> None:
    async def race(database: Database) -> list[bool]:
        return list(
            await asyncio.gather(
                *(seed_bundled_embedding(database.session_factory) for _ in range(4))
            )
        )

    assert sorted(_run(race)) == [False, False, False, True]
    assert len(_rows(owner_engine)) == 1


def test_the_seeded_row_keeps_the_old_compose_vector_space(owner_engine: Engine) -> None:
    """The runtime built from the seed embeds exactly as the old env default did.

    Chunks record ``embedding_model`` and their vector size; the worker
    re-embeds only vectors outside the active ``(model, dimension)`` space. The
    removed Compose defaults were ``blink-multilingual-64M`` and 256, so a
    deployment that embedded with them sees no stale vector.
    """
    assert _seed() is True
    settings = Settings(_env_file=None)
    runtime = AiRuntime(
        builder=ProviderFactory(settings),
        cipher=SecretCipher(Fernet.generate_key()),
        defaults=provider_defaults_from_settings(settings),
    )

    _run(lambda database: reload_ai_runtime(runtime, database.session_factory))

    assert (runtime.embedder.model_name, runtime.embedder.dimension) == (
        "blink-multilingual-64M",
        256,
    )
    assert runtime.embedding_config.source == "database"
    assert runtime.embedding_config.base_url == "http://embedding:8000/v1"


def test_the_seed_names_the_model_the_bundled_service_serves() -> None:
    """The seeded model name is the one the default ``embedding`` image reports."""
    model_source = (REPOSITORY_ROOT / "docker/embedding/blink/model.py").read_text()
    served = re.search(r'^MODEL_NAME = "([^"]+)"', model_source, re.MULTILINE)
    assert served is not None
    assert served.group(1) == BUNDLED_EMBEDDING.model

    compose = (REPOSITORY_ROOT / "docker-compose.yml").read_text()
    assert "APSOR_EMBEDDING_MODEL" not in compose
    assert "APSOR_EMBEDDING_DIMENSION" not in compose
    for override in ("docker-compose.embedding-a8m.yml", "docker-compose.embedding-external.yml"):
        assert "APSOR_EMBEDDING_MODEL" not in (REPOSITORY_ROOT / override).read_text()


def test_app_startup_seeds_only_when_the_setting_allows(
    settings: Settings, owner_engine: Engine
) -> None:
    # The external-embedding Compose override (and the test suite) turn it off.
    with TestClient(create_app(settings)):
        pass
    assert _rows(owner_engine) == []

    with TestClient(
        create_app(settings.model_copy(update={"embedding_seed_enabled": True}))
    ) as client:
        runtime = client.app.state.ai_runtime
        assert runtime.embedder.model_name == "blink-multilingual-64M"
        assert runtime.embedder.dimension == 256
    assert [row["model"] for row in _rows(owner_engine)] == ["blink-multilingual-64M"]
