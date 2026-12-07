"""CPU work moved off the event loop changes nothing the model or a caller sees.

The search reranks run on the process's bounded CPU pool, an agent step loads
its transcript once, and the DeepSeek tokenizer encodes through the
GIL-releasing call. Each test runs both ways and compares bytes.
"""

import asyncio
import json
import logging
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from functools import partial
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.engine import Engine

from app.infrastructure.ai import token_counting
from app.infrastructure.logger.loop_monitor import EventLoopLagMonitor
from app.module.agent.domain.agent_domain import (
    KIND_COMPACTION,
    StoredEntryText,
    TranscriptEntry,
    parse_edits,
    transcript_from_stored_text,
)
from app.module.agent.domain.self_compaction_domain import without_stale_compaction_turns
from app.module.agent.model.agent_model import AgentEntryModel
from app.module.agent.protocol.chat_generator_protocol import ChatResult, ChatToolCall
from app.module.agent.repository.agent_repository import AgentRepository
from app.module.agent.service import agent_service as agent_service_module
from app.module.agent.test.fake_chat_generator import (
    FakeChatGenerator,
    text_result,
    tool_calls_result,
)
from app.module.knowledge.domain.candidate_bm25_domain import (
    candidate_bm25_with_fallback,
    fuse_vector_and_text,
    rerank_candidates,
)
from app.module.knowledge.service.cache_keys import user_version_scope
from app.shared.cpu_runner import executor_cpu_runner, run_inline
from app.shared.phase_timer import PhaseTimer
from app.shared.text import ngram
from app.shared.text.ngram import normalize_text, unique_query_terms
from tests import test_agent_self_compaction as compaction_tests
from tests.helpers import create_memory, create_text
from tests.test_context_token_count import _tiny_tokenizer

ARCHIVE_TEXTS = (
    "家庭旅行的照片放在台北的資料夾裡。 The family trip photos from Taipei are archived here.",
    "會議記錄：預算 budget review for the workshop, 2023 年第三季。",
    "A long note about the archive: memory, budget, photos, and the 台北 trip again.",
    "學校的作業和工作的筆記。 School homework and work notes, unrelated to travel.",
)


def test_rerank_candidates_is_the_two_step_rerank() -> None:
    texts = {index: text for index, text in enumerate(ARCHIVE_TEXTS * 8)}
    order = list(reversed(texts))
    for query in ("台北 旅行 照片", "budget 2023", "完全無關"):
        terms = unique_query_terms(query)
        scores, used = candidate_bm25_with_fallback(texts, terms)
        assert rerank_candidates(order, texts, terms, k=60.0) == (
            scores,
            used,
            fuse_vector_and_text(order, scores, k=60.0),
        )


def test_executor_runner_returns_what_inline_returns() -> None:
    texts = {index: text for index, text in enumerate(ARCHIVE_TEXTS * 64)}
    terms = unique_query_terms("台北 budget")
    order = list(texts)

    async def both() -> tuple[Any, Any]:
        with ThreadPoolExecutor(max_workers=2) as pool:
            pooled = await executor_cpu_runner(pool)(
                rerank_candidates, order, texts, terms, k=60.0
            )
        return pooled, await run_inline(rerank_candidates, order, texts, terms, k=60.0)

    pooled, inline = asyncio.run(both())
    assert pooled == inline


def _per_character_normalize(value: str) -> str:
    """The per-character loop ``normalize_text`` replaced with a translate table."""
    normalized = unicodedata.normalize("NFKC", value).lower()
    characters: list[str] = []
    for character in normalized:
        category = unicodedata.category(character)
        if character.isspace() or category[0] in {"L", "N", "M"}:
            characters.append(character)
        else:
            characters.append(" ")
    return " ".join("".join(characters).split())


def test_normalize_text_matches_the_per_character_loop() -> None:
    every_character = "".join(
        chr(code) for code in range(0x110000) if not 0xD800 <= code <= 0xDFFF
    )
    assert normalize_text(every_character) == _per_character_normalize(every_character)
    # Only the Basic Multilingual Plane is remembered: the table stays bounded.
    assert max(ngram._TERM_CHARACTERS) < 0x10000
    for text_value in (*ARCHIVE_TEXTS, "Ｆｕｌｌ－ｗｉｄｔｈ ①②③ café\u0301 — ok!\t\n"):
        assert normalize_text(text_value) == _per_character_normalize(text_value)


def _seed(client: TestClient) -> None:
    for index, content in enumerate(ARCHIVE_TEXTS):
        create_text(client, f"/offload/note-{index}.md", content * 6, "2026-09-01T09:00:00Z")
        create_memory(client, content, "2026-09-02T10:00:00Z")


def _fresh_cache(client: TestClient) -> None:
    """Start a new search cache version so the next search really runs."""
    user_id = int(client.get("/api/v1/auth/me").json()["user_id"])
    state = client.app.state
    client.portal.call(state.cache.bump_version, user_version_scope(user_id))


def _tool_results(owner_engine: Engine, conversation_id: int) -> list[str]:
    with owner_engine.connect() as connection:
        rows = connection.execute(
            text(
                "SELECT model FROM agent_entry WHERE conversation_id = :c "
                "AND kind = 'pi.tool-result' ORDER BY id"
            ),
            {"c": conversation_id},
        ).scalars()
        return [json.dumps(row, ensure_ascii=False, sort_keys=True) for row in rows]


def _search_run(client: TestClient, owner_engine: Engine) -> tuple[dict[str, Any], list[str]]:
    _fresh_cache(client)
    response = client.get(
        "/api/v1/search",
        params={"query": "台北 旅行 budget", "result_number": 4, "include_history": True},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    body.pop("elapsed_ms")
    _fresh_cache(client)
    client.app.state.agent_chat_generator = FakeChatGenerator(
        [
            tool_calls_result(
                [
                    ("search_knowledge", {"query": "台北 旅行 照片", "result_number": 4}),
                    ("search_knowledge", {"query": "budget 2023 會議"}),
                ]
            ),
            text_result("done"),
        ]
    )
    conversation = client.post("/api/v1/agent/conversations", json={"title": "offload"})
    conversation_id = int(conversation.json()["id"])
    run = client.post(
        f"/api/v1/agent/conversations/{conversation_id}/messages",
        json={"content": "Find the Taipei trip."},
        headers={"Accept": "application/json"},
    )
    assert run.status_code == 200, run.text
    assert run.json()["run"]["status"] == "completed"
    return body, _tool_results(owner_engine, conversation_id)


def test_search_and_tool_results_are_identical_on_the_cpu_pool(
    client: TestClient, owner_engine: Engine
) -> None:
    _seed(client)
    state = client.app.state
    pooled_runner = state.cpu_runner
    assert pooled_runner is not run_inline

    pooled_search, pooled_tools = _search_run(client, owner_engine)
    state.cpu_runner = run_inline
    try:
        inline_search, inline_tools = _search_run(client, owner_engine)
    finally:
        state.cpu_runner = pooled_runner

    assert pooled_search["file_results"] and pooled_search["memory_results"]
    assert pooled_search == inline_search
    assert len(pooled_tools) == 2
    assert pooled_tools == inline_tools


def _dumps(value: Any) -> str:
    # Key order is kept: byte-identical means the same order too.
    return json.dumps(value, ensure_ascii=False, default=str)


async def _legacy_entries(
    repository: AgentRepository, conversation_id: int, cutoff_entry_id: int | None
) -> list[TranscriptEntry]:
    """The transcript as it was loaded before: ORM rows, JSONB decoded by the driver."""
    async with repository._read() as session:
        statement = select(AgentEntryModel).where(
            AgentEntryModel.conversation_id == conversation_id,
            AgentEntryModel.user_id == repository.user_id,
        )
        if cutoff_entry_id is not None:
            statement = statement.where(AgentEntryModel.id <= cutoff_entry_id)
        rows = (await session.execute(statement.order_by(AgentEntryModel.id.asc()))).scalars()
        return [
            TranscriptEntry(
                id=row.id,
                kind=row.kind,
                messages=tuple(row.model or []),
                data=row.data,
                head_entry_id=row.head_entry_id,
                edits=parse_edits(row.edits),
                by_run_id=row.by_run_id,
            )
            for row in rows
        ]


@dataclass
class _StepChecks:
    """What ``_check_every_step`` compared during a run."""

    contexts: list[tuple[str, str]] = field(default_factory=list)
    measures: list[tuple[Any, Any]] = field(default_factory=list)
    entry_checks: int = 0
    # Per context build: whether it loaded the transcript instead of reusing
    # the step's load. Only a step that wrote entries since (a compaction) may.
    context_loaded: list[bool] = field(default_factory=list)


def _check_every_step(monkeypatch: pytest.MonkeyPatch) -> _StepChecks:
    """Rebuild every step's context and measure with the previous loader.

    At each step the context and the status measure are built twice at the
    same moment: from the step's reused transcript (JSON text decoded on the
    CPU pool) and from a fresh load the way it was loaded before (ORM rows,
    JSONB decoded by the driver on the loop). The decoded entries are compared
    too, and each context build records whether it loaded the transcript.
    """
    service_class = agent_service_module.AgentService
    original_context = service_class._context_for_step
    original_measure = service_class._measure_context
    original_load = AgentRepository.load_context_entries
    checks = _StepChecks()
    loads = 0

    async def counting_load(self: AgentRepository, *args: Any, **kwargs: Any) -> Any:
        nonlocal loads
        loads += 1
        return await original_load(self, *args, **kwargs)

    async def legacy_load(self: Any, conversation_id: int, cutoff_entry_id: int | None) -> Any:
        return without_stale_compaction_turns(
            await _legacy_entries(self.repository, conversation_id, cutoff_entry_id),
            self._compaction_run_key,
        )

    async def fresh(self: Any, method: Any, *args: Any, **kwargs: Any) -> Any:
        memo, self._transcript_memo = self._transcript_memo, None
        self._load_transcript = partial(legacy_load, self)
        try:
            return await method(self, *args, **kwargs)
        finally:
            del self._load_transcript
            self._transcript_memo = memo

    async def check_entries(self: Any, conversation_id: int, cutoff_entry_id: int) -> None:
        stored = await original_load(
            self.repository, conversation_id, cutoff_entry_id=cutoff_entry_id
        )
        assert all(isinstance(row, StoredEntryText) for row in stored)
        decoded = await self.cpu_runner(transcript_from_stored_text, stored)
        legacy = await _legacy_entries(self.repository, conversation_id, cutoff_entry_id)
        assert decoded == legacy
        assert repr(decoded) == repr(legacy)  # dict key order included
        checks.entry_checks += 1

    async def checked_context(self: Any, *args: Any, **kwargs: Any) -> Any:
        before = loads
        reused = await original_context(self, *args, **kwargs)
        checks.context_loaded.append(loads != before)
        rebuilt = await fresh(self, original_context, *args, **kwargs)
        await check_entries(self, *args[:2])
        checks.contexts.append((_dumps(asdict(reused)), _dumps(asdict(rebuilt))))
        return reused

    async def checked_measure(self: Any, *args: Any, **kwargs: Any) -> Any:
        reused = await original_measure(self, *args, **kwargs)
        checks.measures.append((reused, await fresh(self, original_measure, *args, **kwargs)))
        return reused

    monkeypatch.setattr(AgentRepository, "load_context_entries", counting_load)
    monkeypatch.setattr(service_class, "_context_for_step", checked_context)
    monkeypatch.setattr(service_class, "_measure_context", checked_measure)
    return checks


def _assert_identical(checks: _StepChecks) -> None:
    assert checks.contexts
    assert checks.entry_checks == len(checks.contexts)
    for reused, rebuilt in checks.contexts:
        assert reused == rebuilt
    for reused_measure, rebuilt_measure in checks.measures:
        assert reused_measure == rebuilt_measure


def _send_one(client: TestClient, conversation_id: int, content: str) -> dict[str, Any]:
    run = client.post(
        f"/api/v1/agent/conversations/{conversation_id}/messages",
        json={"content": content},
        headers={"Accept": "application/json"},
    )
    assert run.status_code == 200, run.text
    body: dict[str, Any] = run.json()
    assert body["run"]["status"] == "completed"
    return body


def test_one_transcript_load_per_step_builds_identical_context(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every step's context equals the one the previous loader gave.

    The provider request is checked against the reused build too.
    """
    _seed(client)
    checks = _check_every_step(monkeypatch)
    generator = FakeChatGenerator(
        [
            tool_calls_result([("search_knowledge", {"query": "台北 旅行"})]),
            tool_calls_result([("search_knowledge", {"query": "budget 會議"})]),
            text_result("done"),
        ]
    )
    generator.report_request_tokens = True
    client.app.state.agent_chat_generator = generator
    conversation = client.post("/api/v1/agent/conversations", json={"title": "steps"})
    _send_one(client, int(conversation.json()["id"]), "Look twice, then answer.")

    assert len(checks.contexts) == 3
    assert len(checks.measures) == 3
    # The compaction check already loaded each step's transcript.
    assert checks.context_loaded == [False, False, False]
    _assert_identical(checks)
    # What was sent (without the trailing status block) is the reused build.
    sent = [_dumps(request.messages[:-1]) for request in generator.requests]
    built = []
    for reused, _rebuilt in checks.contexts:
        context = json.loads(reused)
        system = [context["system_message"]] if context["system_message"].get("content") else []
        built.append(_dumps(system + context["messages"]))
    assert sent == built


def test_a_compaction_due_step_builds_identical_context(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The compaction turn and the continued turn read what a fresh load gives."""
    monkeypatch.setattr(FakeChatGenerator, "report_request_tokens", True)
    conversation_id = compaction_tests._long_history(client)
    checks = _check_every_step(monkeypatch)
    generator = FakeChatGenerator(
        [text_result(compaction_tests.HANDOFF), text_result("It is dated 2021-06-03.")]
    )
    client.app.state.agent_chat_generator = generator
    body = _send_one(client, conversation_id, "When was it bought?")

    assert body["answer"] == "It is dated 2021-06-03."
    kinds = [entry["kind"] for entry in compaction_tests._entries(client, conversation_id)]
    assert KIND_COMPACTION in kinds
    assert len(generator.requests) == 2
    # The compaction turn builds its own context; the continued turn is the
    # step's one build, and the compaction wrote entries, so it loads afresh.
    assert checks.context_loaded == [True]
    # One measure before the compaction request, one before the answer.
    assert len(checks.measures) == 2
    _assert_identical(checks)


def test_a_cut_off_tool_call_retry_builds_identical_context(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The retried request after a cut-off tool call measures a fresh load's context."""
    cut = ChatResult(
        text="",
        tool_calls=[
            ChatToolCall(
                call_id="call_edit",
                name="text_edit",
                arguments={},
                raw_arguments='{"path":"/Notes/long.md","old_str":"","new_str":"# Long\\n'
                + "x" * 900,
                parse_error="Unterminated string",
            )
        ],
        finish_reason="length",
        model="fake-chat",
        usage={"prompt_tokens": 40, "completion_tokens": 900, "total_tokens": 940},
    )
    checks = _check_every_step(monkeypatch)
    generator = FakeChatGenerator([cut, text_result("I will write it in parts.")])
    generator.report_request_tokens = True
    client.app.state.agent_chat_generator = generator
    conversation = client.post("/api/v1/agent/conversations", json={"title": "cut"})
    _send_one(client, int(conversation.json()["id"]), "Write a long note.")

    assert len(generator.requests) == 2
    assert "Write a large file in parts" in str(generator.requests[1].messages[-1]["content"])
    # Both requests come from one step: one context, a measure for each request.
    assert len(checks.contexts) == 1
    assert len(checks.measures) == 2
    assert checks.context_loaded == [False]
    _assert_identical(checks)


def test_tokenizer_count_matches_plain_encode(tmp_path: Path) -> None:
    path = _tiny_tokenizer(tmp_path)
    line = "hello world receipt unknown hello\n"
    # Several pieces: the encoder splits long text at line breaks.
    long_text = line * (token_counting._ENCODE_PIECE_CHARS // len(line) * 3)
    tokenizer = token_counting._tokenizer(path)
    for sample in ("hello world", long_text):
        expected = sum(
            len(tokenizer.encode(piece, add_special_tokens=False).ids)
            for piece in token_counting._pieces(sample)
        )
        assert token_counting._encode_length(path, sample) == expected
    assert len(token_counting._pieces(long_text)) > 1


def _block_the_loop(seconds: float) -> None:
    """Synchronous work on the loop thread: the stall the monitor must see."""
    time.sleep(seconds)


def test_loop_monitor_warns_about_a_stall(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.WARNING)

    async def stall() -> int:
        monitor = EventLoopLagMonitor(warn_ms=50, interval_seconds=0.01)
        monitor.start()
        await asyncio.sleep(0.03)
        _block_the_loop(0.2)
        await asyncio.sleep(0.03)
        await monitor.stop()
        return monitor.max_lag_ms

    assert asyncio.run(stall()) >= 150
    assert "event loop lag lag_ms=" in caplog.text


def test_loop_monitor_off_at_zero() -> None:
    async def run() -> bool:
        monitor = EventLoopLagMonitor(warn_ms=0)
        monitor.start()
        started = monitor._task is not None
        await monitor.stop()
        return started

    assert asyncio.run(run()) is False


def test_phase_timer_renders_accumulated_phases() -> None:
    timer = PhaseTimer()
    timer.add("load", 0.25)
    timer.add("build", 0.004)
    timer.add("load", 0.5)
    assert timer.render() == "load_ms=750 build_ms=4"
