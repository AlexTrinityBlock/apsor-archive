"""Every model-facing context block is strict, well-formed XML.

Each renderer is fed hostile content (``</reply>``, ``&``, ``<``, quotes, and
``]]>``) and its output is parsed with a standard XML parser. The parser only
ever reads this module's own rendered output, never external input. The replay
tests prove the provider context stays append-only: a conversation frozen
before strict context XML renders its history with the legacy bytes, and a new
conversation's earlier messages never change when entries are appended.
"""

import asyncio
import json
import random
import xml.etree.ElementTree as ET  # nosec B405 - parses only our own rendered output
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest

from app.module.agent.domain.agent_domain import (
    KIND_ASSISTANT,
    KIND_SYSTEM,
    KIND_USER,
    TranscriptEntry,
)
from app.module.agent.domain.agent_status_domain import (
    AGENT_STATUS_SECTION_NAME,
    ATTRIBUTE_DESCRIPTIONS,
    AgentStatus,
    WithheldTool,
    render_agent_status,
    render_context_overflow_notice,
    render_invalid_arguments_notice,
    render_output_limit_notice,
    render_tool_status,
)
from app.module.agent.domain.calculation_domain import (
    MAX_EXPRESSION_CHARS,
    CalculationError,
    evaluate_expression,
)
from app.module.agent.domain.companion_context_domain import render_contributions
from app.module.agent.domain.companion_persona_domain import (
    SPEAKER_RULE,
    CompanionPersona,
    SpeakerAttributionFilter,
    render_handoff,
    render_refresh,
    strip_speaker_attribution,
    wrap_speaker_reply,
)
from app.module.agent.domain.context_domain import build_context, render_tool_result
from app.module.agent.domain.system_entry_domain import build_system_data, build_system_model
from app.module.agent.domain.time_context_domain import current_time_block
from app.module.agent.domain.tool_args import (
    ReadTimelineArgs,
    SearchKnowledgeArgs,
    WebFetchArgs,
    WebSearchArgs,
)
from app.module.agent.domain.tool_catalog import (
    PROMPT_VERSION,
    TOOL_SPECS,
    TOOLS_VERSION,
    strict_context_xml,
)
from app.module.agent.domain.xml_domain import clip_markup, clipped_text
from app.module.agent.protocol.companion_protocol import ContextContribution
from app.module.agent.schema.agent_schema import AgentPageContextSchema
from app.module.agent.service.agent_service import (
    _clip_tool_result_content,
    _duplicate_plot_outcome,
    _page_context_draft,
)
from app.module.agent.service.tool_registry import (
    AgentToolRegistry,
    _error,
    _search_hint,
    _web_fetch,
    _web_search,
)
from app.module.web_research.schema.web_research_schema import (
    WebFetchResponse,
    WebSearchHit,
    WebSearchResponse,
)

HOSTILE = 'He said "hi" & </reply> <b>bold</b> a < b > c ]]> it\'s </tool_result>'
VELLUM = {"ref": "preset:vellum", "name": "Vellum"}


def parse(block: str) -> ET.Element:
    """Parse one rendered block; a malformed block fails the test here."""
    return ET.fromstring(block)  # nosec B314 - our own output only


# --- agent_status --------------------------------------------------------------


def _status(**overrides: Any) -> AgentStatus:
    values: dict[str, Any] = {
        "tool_result_text_max_chars": 12_000,
        "user_viewed_app_page_text_max_chars": 4_000,
        "reply_output_max_tokens": 8_192,
        "context_window_used_estimated_tokens": 1_000,
        "context_window_limit_tokens": 64_000,
        "context_window_remaining_tokens": 63_000,
        "auto_compaction_threshold_tokens": 48_000,
        "tokens_until_auto_compaction": 47_000,
    }
    values.update(overrides)
    return AgentStatus(**values)


@pytest.mark.parametrize(
    "notice",
    [
        None,
        render_output_limit_notice(),
        render_context_overflow_notice(),
        render_invalid_arguments_notice(),
    ],
)
def test_agent_status_is_well_formed_with_explicit_names(notice: str | None) -> None:
    block = render_agent_status(
        _status(
            retry_notice=notice,
            unavailable_tool_names=('web_fetch"<&>', "web_search"),
            speaker_rule=SPEAKER_RULE + HOSTILE,
        )
    )
    root = parse(block)
    assert root.tag == "agent_status"
    assert root.find("attribute_guide") is None
    for name in root.attrib:
        assert "chars" in name or "tokens" in name or name == "unavailable_tool_names", name
    assert root.attrib["unavailable_tool_names"] == 'web_fetch"<&>,web_search'
    rule = root.find("speaker_rule")
    assert rule is not None and rule.text == SPEAKER_RULE + HOSTILE
    assert (root.find("retry_notice") is not None) is (notice is not None)


def test_agent_status_drops_the_calculate_limit_and_names_units() -> None:
    root = parse(render_agent_status(_status()))
    assert "max_expression_chars" not in root.attrib
    assert not any("expression" in name for name in root.attrib)
    assert set(root.attrib) == {
        "tool_result_text_max_chars",
        "user_viewed_app_page_text_max_chars",
        "reply_output_max_tokens",
        "context_window_used_estimated_tokens",
        "context_window_limit_tokens",
        "context_window_remaining_tokens",
        "auto_compaction_threshold_tokens",
        "tokens_until_auto_compaction",
    }


def test_agent_status_without_children_is_self_closing() -> None:
    block = render_agent_status(_status(reply_output_max_tokens=0))
    assert block.endswith(" />")
    assert "reply_output_max_tokens" not in parse(block).attrib


def test_frozen_system_prompt_explains_every_status_attribute_once() -> None:
    data = build_system_data(provider="fake", model="fake-model", sections=[])
    assert data["prompt_version"] == PROMPT_VERSION == "archive-agent-v34"
    guide = next(s for s in data["sections"] if s["name"] == AGENT_STATUS_SECTION_NAME)
    assert guide["title"] == "The <agent_status> block"
    tool_status = render_tool_status(
        [WithheldTool("web_fetch", "no_provider"), WithheldTool("web_search", "no_provider")],
        {"web_fetch", "web_search", "search_knowledge"},
    )
    full = render_agent_status(_status(tool_status=tool_status, reply_output_max_tokens=1))
    names = set(parse(full).attrib)
    assert names == {name for name, _ in ATTRIBUTE_DESCRIPTIONS}
    for name in names:
        assert f"- {name}: " in guide["content"], name
    # From archive-agent-v32 the guide explains <tool_status>, not the legacy
    # attribute, which new conversations never receive.
    assert "unavailable_tool_names" not in guide["content"]
    assert "A <tool_status> child appears only when" in guide["content"]
    assert "do not claim to have browsed" in guide["content"]
    assert parse(full).find("tool_status") is not None
    # The rendered prompt carries the section; the per-request block does not.
    assert "The <agent_status> block" in build_system_model(data)[0]["content"]
    assert "Its attributes are" not in full


# --- calculate limit -------------------------------------------------------------


def test_calculate_limit_has_one_source_and_is_stated_in_the_tool() -> None:
    spec = next(spec for spec in TOOL_SPECS if spec.name == "calculate")
    assert f"at most {MAX_EXPRESSION_CHARS} characters" in spec.description
    schema = spec.parameters()["properties"]["expression"]
    assert schema["maxLength"] == MAX_EXPRESSION_CHARS


def test_an_over_long_expression_error_states_the_limit_and_the_fix() -> None:
    registry = AgentToolRegistry(SimpleNamespace())  # type: ignore[arg-type]
    expression = "1+" * MAX_EXPRESSION_CHARS + "1"
    _arguments, outcome = registry.validate_arguments("calculate", {"expression": expression})
    assert outcome is not None and outcome.error_code == "invalid_tool_arguments"
    root = parse(outcome.content)
    detail = root.text or ""
    assert f"is {len(expression)} characters long" in detail
    assert f"the maximum is {MAX_EXPRESSION_CHARS} characters" in detail
    assert "Split the work into several calculate calls." in detail


def test_the_evaluator_explains_its_own_limit_and_grammar() -> None:
    with pytest.raises(CalculationError, match=f"the maximum is {MAX_EXPRESSION_CHARS}"):
        evaluate_expression("1" * (MAX_EXPRESSION_CHARS + 1))
    with pytest.raises(CalculationError, match="Use only numbers"):
        evaluate_expression("x.y")


# --- renamed argument ------------------------------------------------------------


@pytest.mark.parametrize("model", [SearchKnowledgeArgs, ReadTimelineArgs])
def test_include_superseded_replaces_the_misleading_name_compatibly(
    model: type[SearchKnowledgeArgs] | type[ReadTimelineArgs],
) -> None:
    base: dict[str, Any] = (
        {"query": "q"} if model is SearchKnowledgeArgs else {"year": 2026, "month": 1, "day": 2}
    )
    schema = model.model_json_schema()["properties"]
    assert "include_superseded" in schema and "include_history" not in schema
    legacy = model.model_validate({**base, "include_history": True})
    assert legacy.include_superseded is True
    with pytest.raises(ValueError, match="include_superseded only"):
        model.model_validate({**base, "include_history": True, "include_superseded": False})


def test_every_tool_argument_is_described() -> None:
    undocumented = [
        f"{spec.name}.{name}"
        for spec in TOOL_SPECS
        for name, prop in spec.parameters()["properties"].items()
        if not prop.get("description")
        and spec.name not in {"companion_action"}
        and name not in {"figure"}
    ]
    assert undocumented == [], undocumented


# --- user-entry suffixes ---------------------------------------------------------


def test_current_time_is_one_element_per_fact() -> None:
    block = current_time_block(
        now=datetime(2026, 11, 28, 14, 30, tzinfo=UTC),
        client_timezone="Europe/Paris",
        client_utc_offset_minutes=None,
        server_timezone="UTC",
    )
    root = parse(block)
    assert root.tag == "current_time"
    assert root.findtext("utc") == "2026-11-28T14:30:00Z"
    timezone = root.find("timezone")
    assert timezone is not None and timezone.text == "Europe/Paris"
    assert timezone.attrib == {"utc_offset": "UTC+01:00", "source": "browser"}
    assert root.findtext("part_of_day") == "afternoon"


def _persona(name: str, content: str) -> CompanionPersona:
    return CompanionPersona(ref="preset:x", name=name, locale="en", content=content)


@pytest.mark.parametrize(
    "block",
    [
        render_handoff(_persona(HOSTILE, "# Persona\n" + HOSTILE), HOSTILE),
        render_handoff(None, HOSTILE),
        render_refresh(_persona(HOSTILE, HOSTILE)),
    ],
)
def test_companion_handoff_is_well_formed_with_hostile_names_and_persona(block: str) -> None:
    root = parse(block)
    assert root.tag == "companion_handoff"
    assert root.attrib["kind"] in {"switch", "guidance_refresh"}
    note = root.findtext("note") or ""
    assert HOSTILE in note
    persona = root.find("persona")
    if persona is not None:
        assert HOSTILE in (persona.text or "")
    assert "<reply" not in SPEAKER_RULE


def test_librarian_memories_are_well_formed_with_hostile_text() -> None:
    block = render_contributions(
        [
            ContextContribution(
                id='a"&<',
                weight="heart",
                text=HOSTILE,
                moment="topical",
                guidance=HOSTILE,
            )
        ]
    )
    root = parse(block)
    assert root.tag == "librarian_memories"
    memory = root.find("librarian_memory")
    assert memory is not None and memory.text == HOSTILE and memory.attrib["id"] == 'a"&<'


def test_page_context_clips_with_a_structural_marker() -> None:
    draft, _key = _page_context_draft(
        AgentPageContextSchema(key="k", path='/p"<>', title=HOSTILE, text=HOSTILE * 20),
        max_chars=100,
    )
    assert draft is not None
    root = parse(draft.messages[0]["content"])
    assert root.attrib["source"] == "page_the_user_is_viewing_in_the_app"
    assert root.attrib["truncated"] == "true"
    assert root.attrib["title"] == HOSTILE
    text = root.find("text")
    assert text is not None and len(text.text or "") <= 100
    marker = text.find("truncated")
    assert marker is not None
    assert marker.attrib["reason"] == "user_viewed_app_page_text_max_chars"
    assert marker.attrib["limit_chars"] == "100"


# --- tool results ----------------------------------------------------------------


class _FakeWeb:
    async def fetch(self, url: str, *, page: int | None, offset: int | None) -> WebFetchResponse:
        return WebFetchResponse(
            provider="fake",
            url=url,
            content=HOSTILE * 3,
            elapsed_ms=1,
            retrieved_at=datetime(2026, 11, 28, tzinfo=UTC),
            page=1,
            total_pages=2,
            page_chars=len(HOSTILE) * 3,
            total_chars=len(HOSTILE) * 6,
            has_more=True,
            next_page=2,
        )

    async def search(self, query: str, **_kwargs: Any) -> WebSearchResponse:
        return WebSearchResponse(
            provider="fake",
            query=query,
            results=[
                WebSearchHit(title=HOSTILE, url="https://example.com/?a=1&b=2", content=HOSTILE)
            ],
            retrieved_at=datetime(2026, 11, 28, tzinfo=UTC),
            elapsed_ms=1,
        )


def _services() -> Any:
    return SimpleNamespace(web_research_service=_FakeWeb(), web_sources=None)


def test_web_fetch_result_is_well_formed_and_ends_with_a_fetch_hint() -> None:
    content, _data, _ = asyncio.run(
        _web_fetch(WebFetchArgs(url="https://example.com"), _services())
    )
    root = parse(render_tool_result("call<1>", 'web"fetch', content))
    fetch = root.find("web_fetch")
    assert fetch is not None and HOSTILE in (fetch.text or "")
    hint = fetch.find("fetch_hint")
    assert hint is not None
    assert hint.text == "Page 1 of 2. More content: call web_fetch again with page=2."
    assert "[web_fetch:" not in content


def test_web_search_result_is_well_formed() -> None:
    content, _data, _ = asyncio.run(_web_search(WebSearchArgs(query=HOSTILE[:100]), _services()))
    root = parse(render_tool_result("c1", "web_search", content))
    search = root.find("web_search")
    assert search is not None
    result = search.find("result")
    assert result is not None and result.attrib["title"] == HOSTILE
    assert search.find("search_hint") is not None


@pytest.mark.parametrize(
    "block",
    [
        _error("calculate", "calculation_error", HOSTILE * 40, 1).content,
        _search_hint(provider_truncated=True, excerpts_clipped=True),
        _duplicate_plot_outcome(HOSTILE).content,
    ],
)
def test_small_tool_blocks_are_well_formed(block: str) -> None:
    parse(render_tool_result("c1", "tool", block))


def _nested_result() -> str:
    sources = "".join(
        f'<source kind="file" id="{index}" path="/a&amp;b">{clipped_text(HOSTILE * 5, 60)}</source>'
        for index in range(30)
    )
    history = '<history id="1"><history_message id="2">x</history_message></history>'
    return f'<result_counts files="30" />{sources}{history}'


@pytest.mark.parametrize("limit", [120, 333, 500, 1_000, 2_000, 5_000])
def test_clip_markup_keeps_any_clipped_result_well_formed(limit: int) -> None:
    body = _nested_result()
    clipped = clip_markup(body, limit, reason="tool_result_text_max_chars")
    assert len(clipped) <= limit
    root = parse(f"<tool_result>{clipped}</tool_result>")
    markers = root.iter("truncated")
    assert any(m.attrib.get("reason") == "tool_result_text_max_chars" for m in markers)


def test_clip_markup_is_a_no_op_within_the_limit_and_falls_back_on_bad_input() -> None:
    body = _nested_result()
    assert clip_markup(body, len(body)) == body
    legacy = '<source kind="fi\n[truncated]'
    assert clip_markup(legacy * 10, 50).endswith("[truncated]")


def test_the_context_ladder_clips_inside_the_envelope_well_formed() -> None:
    content = render_tool_result("c1", "search_knowledge", _nested_result())
    for cap in (8_000, 2_000, 500):
        parse(_clip_tool_result_content(content, cap))


# --- reply wrapper and replay ----------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [HOSTILE, "plain words", "x ]]> y", "</reply>", "a & b", "<![CDATA[ nested ]]>"],
)
def test_strict_reply_wrapper_is_well_formed_and_verbatim(text: str) -> None:
    wrapped = wrap_speaker_reply('Ve"ll<um>', text, strict=True)
    root = parse(wrapped)
    assert root.tag == "reply" and root.attrib["speaker"] == 'Ve"ll<um>'
    assert root.text == f"\n{text}\n"
    if "]]>" not in text:
        # A copied wrapper is stripped back to the exact words. A literal "]]>"
        # stays split across two CDATA sections, which the stream filter
        # cannot rejoin chunk by chunk, so the strip leaves it alone too.
        assert strip_speaker_attribution(wrapped) == text


@pytest.mark.parametrize("text", [HOSTILE.replace("]]>", ""), "a & b", "plain"])
def test_stream_filter_strips_a_copied_strict_wrapper_for_any_chunking(text: str) -> None:
    raw = wrap_speaker_reply("Vellum", text, strict=True)
    rng = random.Random(11)
    for _ in range(50):
        stream = SpeakerAttributionFilter()
        out = ""
        index = 0
        while index < len(raw):
            size = rng.randint(1, 5)
            out += stream.feed(raw[index : index + size])
            index += size
        out += stream.flush()
        assert out == strip_speaker_attribution(raw) == text


def _system(tools_version: str | None) -> TranscriptEntry:
    data: dict[str, Any] = {"companion": {**VELLUM, "locale": "en"}}
    if tools_version is not None:
        data.update({"prompt_version": "archive-agent-v23", "tools_version": tools_version})
    return TranscriptEntry(
        id=1,
        kind=KIND_SYSTEM,
        messages=({"role": "system", "content": "frozen"},),
        data=data,
    )


def _user(entry_id: int, text: str) -> TranscriptEntry:
    return TranscriptEntry(
        id=entry_id, kind=KIND_USER, messages=({"role": "user", "content": text},)
    )


def _assistant(entry_id: int, text: str) -> TranscriptEntry:
    return TranscriptEntry(
        id=entry_id,
        kind=KIND_ASSISTANT,
        messages=({"role": "assistant", "content": text},),
        data={"speaker": VELLUM},
    )


def _wire(messages: list[dict[str, Any]]) -> list[str]:
    return [json.dumps(m, ensure_ascii=False, sort_keys=True) for m in messages]


@pytest.mark.parametrize("tools_version", ["archive-tools-v22", "archive-tools-v21", None])
def test_conversations_frozen_before_strict_xml_replay_legacy_bytes(
    tools_version: str | None,
) -> None:
    entries = [_system(tools_version), _user(2, "Hi"), _assistant(3, HOSTILE), _user(4, "More")]
    assert not strict_context_xml(tools_version)
    context = build_context(entries)
    replies = [m["content"] for m in context.messages if m["role"] == "assistant"]
    # Exactly the rendering before this change, byte for byte.
    assert replies == [f'<reply speaker="Vellum">\n{HOSTILE}\n</reply>']


def test_current_conversations_replay_strict_xml_and_stay_append_only() -> None:
    assert strict_context_xml(TOOLS_VERSION)
    before = [_system(TOOLS_VERSION), _user(2, "Hi"), _assistant(3, HOSTILE), _user(4, "More")]
    old = build_context(before)
    replies = [m["content"] for m in old.messages if m["role"] == "assistant"]
    assert [parse(reply).text for reply in replies] == [f"\n{HOSTILE}\n"]
    new = build_context([*before, _assistant(5, "plain & simple"), _user(6, "Again")])
    assert new.cache_prefix_hash == old.cache_prefix_hash
    assert _wire(new.messages)[: len(old.messages)] == _wire(old.messages)
