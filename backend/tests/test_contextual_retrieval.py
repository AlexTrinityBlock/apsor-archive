"""Contextual retrieval for file chunks.

Every provider is a deterministic fake: the auxiliary context generator is
installed on ``app.state.context_generator`` and embeddings use the offline
signed-hashing embedder. No test reaches a real model.
"""

import asyncio
import json
import re
import struct
from collections.abc import Callable, Iterator
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text
from sqlalchemy.exc import DBAPIError

from app.infrastructure.ai import anthropic_client, deepseek_client
from app.infrastructure.ai.anthropic_client import AnthropicClient
from app.infrastructure.ai.deepseek_client import DeepSeekClient
from app.infrastructure.config.settings import Settings
from app.infrastructure.embedding.hashing_embedder import HashingEmbedder
from app.module.knowledge.dependencies import build_recontextualizer
from app.module.knowledge.domain.chunking_domain import ChunkDraft
from app.module.knowledge.domain.contextual_retrieval_domain import (
    CONTEXT_MAX_OUTPUT_TOKENS,
    CONTEXT_SYSTEM_PROMPT,
    SINGLE_CHUNK_SYSTEM_PROMPT,
    build_context_prompt,
    clean_context,
    compose_contextual_text,
    context_window,
    trim_to_sentence,
)
from app.module.knowledge.domain.vector_recall_domain import to_unit_half
from app.module.knowledge.exception.domain_error import (
    AiProviderError,
    ChatUsageLimitExceededError,
)
from app.module.knowledge.protocol.text_generator_protocol import AiCompletion
from app.module.knowledge.service.chunk_contextualizer import ChunkContextualizer
from app.module.knowledge.service.indexer_service import IndexerService
from app.module.knowledge.service.metered_text_generator import MeteredTextGenerator
from tests.conftest import UserClient, rls_connection
from tests.helpers import create_memory, create_text

CONTEXT_WORD = "contextmarkerword"


# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------


class _FakeContextGenerator:
    """Records every capped call and answers with a deterministic context."""

    def __init__(
        self,
        *,
        answer: Callable[[str, str], str] | None = None,
        failures: int = 0,
        error: Exception | None = None,
        configured: bool = True,
    ) -> None:
        self.calls: list[tuple[str, str, int]] = []
        self._answer = answer or _default_answer
        self._failures = failures
        self._error = error
        self._configured = configured

    @property
    def configured(self) -> bool:
        return self._configured

    @property
    def model_name(self) -> str:
        return "fake-aux"

    async def complete_text(self, system_prompt: str, user_prompt: str) -> AiCompletion:
        raise AssertionError("contextual retrieval must use the capped call")

    async def complete_json(self, system_prompt: str, user_prompt: str) -> AiCompletion:
        raise AssertionError("contextual retrieval must use the capped call")

    async def complete_brief(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        max_tokens: int,
    ) -> AiCompletion:
        self.calls.append((system_prompt, user_prompt, max_tokens))
        if self._error is not None:
            raise self._error
        if self._failures > 0:
            self._failures -= 1
            raise AiProviderError("upstream unavailable", status_code=503, retryable=True)
        return AiCompletion(
            text=self._answer(system_prompt, user_prompt),
            model="fake-aux",
            usage={"prompt_tokens": 40, "completion_tokens": 12, "total_tokens": 52},
        )


def _target_chunk(user_prompt: str) -> str:
    match = re.search(r"<chunk>\n(.*?)\n</chunk>", user_prompt, re.DOTALL)
    if match is not None:
        return match.group(1)
    match = re.search(r'<document path="[^"]*">\n(.*?)\n</document>', user_prompt, re.DOTALL)
    assert match is not None
    return match.group(1)


def _default_answer(_system: str, user_prompt: str) -> str:
    first_word = _target_chunk(user_prompt).split()[0]
    return f"This passage comes from the {CONTEXT_WORD} ledger near {first_word}."


class _RecordingEmbedder:
    model_name = "recording"
    dimension = 4

    def __init__(self) -> None:
        self.texts: list[str] = []

    async def embed(self, texts: list[str]) -> list[list[float]]:
        self.texts.extend(texts)
        return [[1.0, 0.0, 0.0, float(len(item))] for item in texts]


class _MemoryChunkRepository:
    def __init__(self) -> None:
        self.chunks: list[Any] = []

    async def add(self, chunk: Any) -> Any:
        chunk.id = len(self.chunks) + 1
        self.chunks.append(chunk)
        return chunk


def _draft(index: int, content: str) -> ChunkDraft:
    return ChunkDraft(index=index, content=content, char_count=len(content), token_count=3)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def settings(settings: Settings) -> Settings:
    settings.contextual_retrieval_retry_seconds = 0.0
    return settings


@pytest.fixture(autouse=True)
def _small_chunks(client: TestClient) -> None:
    """Small chunks so a short document spans several chunks."""
    response = client.put(
        "/api/v1/settings/file-index",
        json={
            "preset": "custom",
            "chunk_unit": "chars",
            "chunk_size": 1_000,
            "chunk_overlap": 0,
            "file_search_top_k": 8,
        },
    )
    assert response.status_code == 200, response.text


@pytest.fixture
def context_generator(client: TestClient) -> Iterator[_FakeContextGenerator]:
    fake = _FakeContextGenerator()
    client.app.state.context_generator = fake
    try:
        yield fake
    finally:
        client.app.state.context_generator = None


def _paragraph(label: str) -> str:
    sentence = f"{label} describes the archive shelf and its quiet catalogue entries."
    return " ".join([sentence] * 13)


LABELS = ("Alphaword", "Bravoword", "Charlieword", "Deltaword", "Echoword")
DOCUMENT = "\n\n".join(_paragraph(label) for label in LABELS)


def _ingest_async(client: TestClient, path: str, content: str) -> dict[str, Any]:
    queued = client.post("/api/v1/files/text/async", json={"path": path, "content": content})
    assert queued.status_code == 202, queued.text
    assert client.portal is not None
    assert client.portal.call(client.app.state.ingest_worker.run_once) is True
    job = client.get(f"/api/v1/files/ingest-jobs/{queued.json()['id']}").json()
    assert job["status"] == "ready", job
    return job


def _chunk_rows(engine: Engine, user_id: int, source_kind: str = "file") -> list[Any]:
    with engine.connect() as connection:
        return list(
            connection.execute(
                text(
                    "SELECT id, source_id, chunk_index, content, context, token_count, "
                    "embedding::text AS embedding, is_current "
                    "FROM chunk WHERE user_id = :user_id AND source_kind = :kind "
                    "ORDER BY source_id, chunk_index"
                ),
                {"user_id": user_id, "kind": source_kind},
            ).all()
        )


def _fp16(value: float) -> float:
    return float(struct.unpack("<e", struct.pack("<e", value))[0])


def _vector(raw: str) -> list[float]:
    return [float(value) for value in json.loads(raw)]


def _expected_vector(text_value: str) -> list[float]:
    return asyncio.run(HashingEmbedder().embed([text_value]))[0]


def _assert_vector(raw: str, text_value: str) -> None:
    stored = _vector(raw)
    # Stored vectors are fp16 unit vectors of the embedder's output; halfvec's
    # text output is a short decimal, so compare the fp16 values it names.
    expected = to_unit_half(_expected_vector(text_value))
    assert [_fp16(value) for value in stored] == expected


# ---------------------------------------------------------------------------
# Pure rules
# ---------------------------------------------------------------------------


def test_window_selection_first_middle_last_and_single() -> None:
    contents = ["c0", "c1", "c2", "c3", "c4", "c5"]

    first = context_window(contents, 0)
    assert first.before == () and first.after == ("c1", "c2") and first.chunk == "c0"

    middle = context_window(contents, 3)
    assert middle.before == ("c1", "c2") and middle.after == ("c4", "c5")

    second = context_window(contents, 1)
    assert second.before == ("c0",) and second.after == ("c2", "c3")

    last = context_window(contents, 5)
    assert last.before == ("c3", "c4") and last.after == ()
    assert not last.single

    single = context_window(["only"], 0)
    assert single.single
    system, user = build_context_prompt("/notes/only.md", single)
    assert system == SINGLE_CHUNK_SYSTEM_PROMPT
    assert "<chunk>" not in user and "only" in user


def test_prompt_puts_the_document_first_and_the_target_last() -> None:
    window = context_window(["one", "two", "three"], 1)
    system, user = build_context_prompt("/a/b.md", window)
    assert system == CONTEXT_SYSTEM_PROMPT
    assert user.startswith('<document path="/a/b.md">\n<preceding_chunks>\none\n')
    assert user.index("<chunk>\ntwo\n</chunk>") < user.index("<following_chunks>\nthree")
    assert "100 tokens" in system and "same language as the document" in system


def test_truncated_reply_is_trimmed_to_the_last_sentence() -> None:
    assert trim_to_sentence("First sentence. Second one is cut") == "First sentence."
    assert trim_to_sentence("Complete answer.") == "Complete answer."
    assert trim_to_sentence("no boundary at all") == "no boundary at all"
    assert trim_to_sentence("這是第一句。這是被截斷的") == "這是第一句。"
    assert clean_context('Context: "It covers the 2025 budget. And the') == (
        "It covers the 2025 budget."
    )
    assert clean_context("   ") is None


def test_embedding_input_composition() -> None:
    assert compose_contextual_text("Ctx.", "Body") == "Ctx.\n\nBody"
    assert compose_contextual_text(None, "Body") == "Body"
    assert compose_contextual_text("  ", "Body") == "Body"


# ---------------------------------------------------------------------------
# Generator behaviour
# ---------------------------------------------------------------------------


def test_contextualizer_requests_at_most_100_output_tokens() -> None:
    fake = _FakeContextGenerator()
    contextualizer = ChunkContextualizer(fake, user_id=1, retry_seconds=0)
    result = asyncio.run(contextualizer.contextualize("/doc.md", ["a1 x", "b2 y", "c3 z"]))

    assert CONTEXT_MAX_OUTPUT_TOKENS == 100
    assert [max_tokens for _s, _u, max_tokens in fake.calls] == [100, 100, 100]
    assert result.generated == 3
    assert all(context and CONTEXT_WORD in context for context in result.contexts)


def test_contextualizer_retries_with_backoff_then_succeeds() -> None:
    fake = _FakeContextGenerator(failures=2)
    contextualizer = ChunkContextualizer(fake, user_id=1, max_attempts=3, retry_seconds=0)
    result = asyncio.run(contextualizer.contextualize("/doc.md", ["only chunk"]))
    assert result.contexts[0] is not None
    assert len(fake.calls) == 3


def test_contextualizer_falls_back_to_none_and_never_raises() -> None:
    failing = _FakeContextGenerator(failures=100)
    contextualizer = ChunkContextualizer(failing, user_id=1, max_attempts=2, retry_seconds=0)
    result = asyncio.run(contextualizer.contextualize("/doc.md", ["a", "b", "c", "d", "e"]))
    assert result.contexts == [None] * 5
    assert result.generated == 0

    empty = _FakeContextGenerator(
        error=AiProviderError("empty completion", status_code=200, retryable=True)
    )
    no_retry = ChunkContextualizer(empty, user_id=1, max_attempts=3, retry_seconds=0)
    assert asyncio.run(no_retry.contextualize("/doc.md", ["x"])).contexts == [None]
    # A 2xx with an empty answer (reasoning spent the cap) is not retried.
    assert len(empty.calls) == 1

    spent = _FakeContextGenerator(error=ChatUsageLimitExceededError())
    stopped = ChunkContextualizer(spent, user_id=1, concurrency=1, retry_seconds=0)
    assert asyncio.run(stopped.contextualize("/doc.md", ["a", "b", "c"])).contexts == [None] * 3
    assert len(spent.calls) == 1

    unconfigured = _FakeContextGenerator(configured=False)
    skipped = ChunkContextualizer(unconfigured, user_id=1)
    assert asyncio.run(skipped.contextualize("/doc.md", ["a"])).skipped == 1
    assert unconfigured.calls == []

    capped = ChunkContextualizer(_FakeContextGenerator(), user_id=1, max_chunks=2)
    assert asyncio.run(capped.contextualize("/doc.md", ["a", "b", "c"])).skipped == 3


def test_metered_generator_refuses_an_uncapped_inner_generator() -> None:
    class _NoBrief:
        configured = True
        model_name = "plain"

    metered = MeteredTextGenerator(_NoBrief())  # type: ignore[arg-type]
    with pytest.raises(AiProviderError):
        asyncio.run(metered.complete_brief("s", "u", max_tokens=100))


def test_openai_compatible_brief_call_caps_tokens_and_disables_thinking(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "model": "aux",
                "choices": [{"message": {"content": "A context."}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 3, "total_tokens": 13},
            },
        )

    real_client = httpx.AsyncClient

    def factory(*args: Any, **kwargs: Any) -> httpx.AsyncClient:
        del args
        return real_client(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(deepseek_client.httpx, "AsyncClient", factory)
    client = DeepSeekClient(
        api_key="test-key",
        base_url="https://llm.example.com/v1",
        model="aux",
        timeout_seconds=5.0,
        max_tokens=1800,
        temperature=0.2,
        reasoning_effort="high",
    )
    completion = asyncio.run(client.complete_brief("system", "user", max_tokens=100))

    assert completion.text == "A context."
    assert seen[0]["max_tokens"] == 100
    assert "reasoning_effort" not in seen[0]
    assert seen[0]["thinking"] == {"type": "disabled"}


def test_anthropic_brief_call_caps_tokens_at_low_effort(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "model": "claude-haiku-5-5",
                "content": [{"type": "text", "text": "A context."}],
                "stop_reason": "end_turn",
                "usage": {"input_tokens": 10, "output_tokens": 3},
            },
        )

    real_client = httpx.AsyncClient

    def factory(*args: Any, **kwargs: Any) -> httpx.AsyncClient:
        del args
        return real_client(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(anthropic_client.httpx, "AsyncClient", factory)
    client = AnthropicClient(
        api_key="test-key",
        base_url="https://api.anthropic.com",
        model="claude-haiku-5-5",
        timeout_seconds=5.0,
        max_tokens=2000,
        reasoning_effort="high",
    )
    asyncio.run(client.complete_brief("system", "user", max_tokens=100))

    assert seen[0]["max_tokens"] == 100
    assert seen[0]["output_config"] == {"effort": "low"}
    assert "thinking" not in seen[0]


def test_indexer_composes_file_input_and_rejects_non_file_contexts() -> None:
    repository = _MemoryChunkRepository()
    embedder = _RecordingEmbedder()
    indexer = IndexerService(repository, embedder, user_id=1)  # type: ignore[arg-type]

    asyncio.run(
        indexer.index_chunks(
            source_kind="file",
            source_id=7,
            drafts=[_draft(1, "Body one"), _draft(2, "Body two")],
            contexts=["Situating sentence.", None],
        )
    )
    assert sorted(embedder.texts) == sorted(["Situating sentence.\n\nBody one", "Body two"])
    by_index = {chunk.chunk_index: chunk for chunk in repository.chunks}
    assert by_index[1].content == "Body one"
    assert by_index[1].context == "Situating sentence."
    assert by_index[2].context is None
    assert by_index[1].token_count > by_index[2].token_count

    with pytest.raises(ValueError):
        asyncio.run(
            indexer.index_chunks(
                source_kind="memory",
                source_id=1,
                drafts=[_draft(1, "A memory")],
                contexts=["Not allowed."],
            )
        )


# ---------------------------------------------------------------------------
# Durable ingestion
# ---------------------------------------------------------------------------


def test_durable_ingest_stores_context_and_embeds_context_plus_chunk(
    client: TestClient,
    root_account: UserClient,
    owner_engine: Engine,
    context_generator: _FakeContextGenerator,
) -> None:
    job = _ingest_async(client, "/ledger/shelves.md", DOCUMENT)
    rows = [row for row in _chunk_rows(owner_engine, root_account.user_id) if row.is_current]
    assert len(rows) >= 3
    assert job["chunks_total"] == len(rows)

    # One capped call per chunk; the window holds at most two neighbours on
    # each side, and the first/last chunks have no preceding/following text.
    assert len(context_generator.calls) == len(rows)
    assert all(max_tokens == 100 for _s, _u, max_tokens in context_generator.calls)
    prompts = {_target_chunk(user): user for _s, user, _m in context_generator.calls}
    first_prompt = prompts[rows[0].content]
    last_prompt = prompts[rows[-1].content]
    assert "<preceding_chunks>" not in first_prompt and "<following_chunks>" in first_prompt
    assert "<following_chunks>" not in last_prompt and "<preceding_chunks>" in last_prompt
    assert all(user.startswith('<document path="/ledger/shelves.md">') for user in prompts.values())

    joined = "".join(row.content for row in rows)
    for label in LABELS:
        assert label in joined
    for row in rows:
        assert row.context is not None and CONTEXT_WORD in row.context
        # The stored chunk text never contains the context.
        assert CONTEXT_WORD not in row.content
        _assert_vector(row.embedding, f"{row.context}\n\n{row.content}")

    # Reading the file returns the original text, without any context.
    file_id = int(job["file_id"])
    content = client.get(f"/api/v1/files/{file_id}/content")
    assert content.status_code == 200
    assert content.text == DOCUMENT

    # The context is part of the lexical representation, but a hit still
    # displays and cites the untouched chunk text.
    search = client.get("/api/v1/search", params={"query": CONTEXT_WORD, "result_number": 3})
    assert search.status_code == 200, search.text
    results = search.json()["file_results"]
    assert any(int(item["file_id"]) == file_id for item in results)
    assert all(CONTEXT_WORD not in item["content"] for item in results)


def test_single_chunk_file_uses_the_document_summary_path(
    client: TestClient,
    root_account: UserClient,
    owner_engine: Engine,
    context_generator: _FakeContextGenerator,
) -> None:
    _ingest_async(client, "/notes/short.md", "Grandmother planted the walnut tree in 1962.")
    rows = _chunk_rows(owner_engine, root_account.user_id)
    assert len(rows) == 1
    assert len(context_generator.calls) == 1
    system, user, max_tokens = context_generator.calls[0]
    assert system == SINGLE_CHUNK_SYSTEM_PROMPT and max_tokens == 100
    assert "<chunk>" not in user
    assert rows[0].content == "Grandmother planted the walnut tree in 1962."
    assert rows[0].context is not None
    _assert_vector(rows[0].embedding, f"{rows[0].context}\n\n{rows[0].content}")


def test_provider_failure_falls_back_to_plain_embeddings(
    client: TestClient,
    root_account: UserClient,
    owner_engine: Engine,
) -> None:
    fake = _FakeContextGenerator(failures=10_000)
    client.app.state.context_generator = fake
    try:
        _ingest_async(client, "/ledger/fallback.md", DOCUMENT)
    finally:
        client.app.state.context_generator = None
    rows = _chunk_rows(owner_engine, root_account.user_id)
    assert rows and all(row.context is None for row in rows)
    for row in rows:
        _assert_vector(row.embedding, row.content)


def test_non_file_embeddings_are_unaffected(
    client: TestClient,
    root_account: UserClient,
    owner_engine: Engine,
    context_generator: _FakeContextGenerator,
) -> None:
    create_memory(client, "The lighthouse keeper retired in spring.", "2026-03-01T09:00:00Z")
    rows = _chunk_rows(owner_engine, root_account.user_id, "memory")
    assert len(rows) == 1
    assert rows[0].context is None
    _assert_vector(rows[0].embedding, rows[0].content)
    assert context_generator.calls == []

    with owner_engine.begin() as connection, pytest.raises(DBAPIError):
        connection.execute(
            text("UPDATE chunk SET context = 'x' WHERE id = :id"),
            {"id": rows[0].id},
        )


# ---------------------------------------------------------------------------
# Re-contextualize
# ---------------------------------------------------------------------------


def test_recontextualize_fills_only_null_file_contexts(
    client: TestClient,
    root_account: UserClient,
    owner_engine: Engine,
    user_client_factory: Callable[..., UserClient],
) -> None:
    # Request-path writes index plain text (no context).
    create_text(client, "/plain/one.md", DOCUMENT)
    create_memory(client, "A memory that must stay plain.", "2026-03-02T09:00:00Z")
    # A durable ingest with an earlier context keeps it.
    earlier = _FakeContextGenerator(answer=lambda _s, _u: "Earlier context sentence.")
    client.app.state.context_generator = earlier
    _ingest_async(client, "/kept/two.md", "Short note about the harbour crane.")
    other = user_client_factory()
    create_text(other.client, "/other/three.md", "Another account's plain note.")

    before = _chunk_rows(owner_engine, root_account.user_id)
    plain_before = [row for row in before if row.context is None]
    assert plain_before

    fresh = _FakeContextGenerator()
    client.app.state.context_generator = fresh
    try:
        runner = build_recontextualizer(
            client.app.state,
            client.app.state.db,
            user_id=root_account.user_id,
        )
        assert client.portal is not None
        assert client.portal.call(runner.count_files) == 1
        summary = client.portal.call(runner.run)
    finally:
        client.app.state.context_generator = None

    assert summary.files == 1
    assert summary.chunks_updated == len(plain_before)
    after = {row.id: row for row in _chunk_rows(owner_engine, root_account.user_id)}
    for row in before:
        updated = after[row.id]
        assert updated.content == row.content
        if row.context is None:
            assert updated.context is not None and CONTEXT_WORD in updated.context
            _assert_vector(updated.embedding, f"{updated.context}\n\n{updated.content}")
        else:
            assert updated.context == "Earlier context sentence."
            assert updated.embedding == row.embedding
    # Only the plain file was sent to the generator.
    assert len(fresh.calls) == len(plain_before)

    memory_rows = _chunk_rows(owner_engine, root_account.user_id, "memory")
    assert all(row.context is None for row in memory_rows)
    other_rows = _chunk_rows(owner_engine, other.user_id)
    assert other_rows and all(row.context is None for row in other_rows)

    # Context search now finds the re-contextualized file.
    search = client.get("/api/v1/search", params={"query": CONTEXT_WORD})
    assert search.status_code == 200
    assert search.json()["file_results"]


def test_recontextualize_limit_and_noop_rerun(
    client: TestClient,
    root_account: UserClient,
    owner_engine: Engine,
) -> None:
    create_text(client, "/plain/a.md", "First plain note about rowing boats.")
    create_text(client, "/plain/b.md", "Second plain note about lanterns.")
    fake = _FakeContextGenerator()
    client.app.state.context_generator = fake
    try:
        assert client.portal is not None
        limited = build_recontextualizer(client.app.state, client.app.state.db, limit=1)
        assert client.portal.call(limited.run).files == 1
        rest = build_recontextualizer(client.app.state, client.app.state.db)
        assert client.portal.call(rest.run).files == 1
        calls = len(fake.calls)
        again = build_recontextualizer(client.app.state, client.app.state.db)
        assert client.portal.call(again.run).files == 0
        assert len(fake.calls) == calls
    finally:
        client.app.state.context_generator = None
    rows = _chunk_rows(owner_engine, root_account.user_id)
    assert all(row.context is not None for row in rows)


# ---------------------------------------------------------------------------
# Schema and ownership
# ---------------------------------------------------------------------------


def test_migration_adds_context_column_check_and_index(owner_engine: Engine) -> None:
    with owner_engine.connect() as connection:
        column = connection.execute(
            text(
                "SELECT is_nullable, data_type FROM information_schema.columns "
                "WHERE table_name = 'chunk' AND column_name = 'context'"
            )
        ).one()
        assert column.is_nullable == "YES" and column.data_type == "text"
        assert (
            connection.execute(
                text("SELECT 1 FROM pg_constraint WHERE conname = 'ck_chunk_context_file_only'")
            ).scalar_one()
            == 1
        )
        index = connection.execute(
            text(
                "SELECT indexdef FROM pg_indexes WHERE indexname = 'ix_chunk_file_missing_context'"
            )
        ).scalar_one()
        assert "context IS NULL" in index


def test_chunk_context_is_owner_only_under_rls(
    client: TestClient,
    root_account: UserClient,
    owner_engine: Engine,
    user_client_factory: Callable[..., UserClient],
    context_generator: _FakeContextGenerator,
) -> None:
    _ingest_async(client, "/private/ctx.md", "Private note about the attic key.")
    other = user_client_factory()
    with rls_connection(owner_engine, user_id=root_account.user_id, role="root") as connection:
        owned = connection.execute(
            text("SELECT context FROM chunk WHERE source_kind = 'file'")
        ).all()
        assert owned and all(row.context for row in owned)
    with rls_connection(owner_engine, user_id=other.user_id, role="user") as connection:
        assert (
            connection.execute(
                text("SELECT count(*) FROM chunk WHERE context IS NOT NULL")
            ).scalar_one()
            == 0
        )
        updated = connection.execute(
            text("UPDATE chunk SET context = 'stolen' WHERE user_id = :owner"),
            {"owner": root_account.user_id},
        )
        assert updated.rowcount == 0
