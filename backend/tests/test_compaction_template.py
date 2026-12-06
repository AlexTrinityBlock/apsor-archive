"""Deterministic compaction summaries and token estimates.

These are pure domain tests: no database, no provider fake, and no clock. The
compaction builder must be reproducible byte for byte, because the same input
feeds both the stored transcript projection and the fallback boundary.
"""

import json
import math
from typing import Any

import httpx
import httpx2
import pytest

from app.module.agent.domain.agent_domain import (
    KIND_ASSISTANT,
    KIND_COMPACTION,
    KIND_PAGE_CONTEXT,
    KIND_TOOL_RESULT,
    KIND_USER,
    EntryDraft,
    ProviderContext,
    TranscriptEntry,
)
from app.module.agent.domain.compaction_domain import (
    CHARS_PER_ESTIMATED_TOKEN,
    MAX_SUMMARY_ITEM_CHARS,
    MAX_SUMMARY_THINKING_CHARS,
    _summary_lines,
    build_compaction_draft,
    estimate_context_tokens,
    estimate_provider_context_tokens,
)


def _entry(
    entry_id: int,
    kind: str,
    *,
    text: str = "",
    data: dict[str, Any] | None = None,
) -> TranscriptEntry:
    """Build one minimal transcript entry for a deterministic summary."""
    messages: tuple[dict[str, Any], ...] = ()
    if text:
        role = "user" if kind == KIND_USER else "assistant"
        messages = ({"role": role, "content": text},)
    return TranscriptEntry(id=entry_id, kind=kind, messages=messages, data=data)


def _tool_entry(
    entry_id: int,
    tool: str,
    *,
    status: str = "ok",
    error_code: str | None = None,
    arguments: dict[str, Any] | None = None,
) -> TranscriptEntry:
    """Build one tool-result entry with the persisted display arguments."""
    data: dict[str, Any] = {"tool": tool, "status": status}
    if error_code is not None:
        data["error_code"] = error_code
    if arguments is not None:
        data["arguments"] = arguments
    return TranscriptEntry(id=entry_id, kind=KIND_TOOL_RESULT, data=data)


def _summary_text(
    entries: list[TranscriptEntry],
    **kwargs: Any,
) -> str:
    """Extract the provider-visible summary from a compaction draft."""
    draft = build_compaction_draft(entries, reason="manual", auto=False, **kwargs)
    content = draft.messages[0]["content"]
    return content.split("<summary>", 1)[1].rsplit("</summary>", 1)[0]


def _representative_transcript() -> list[TranscriptEntry]:
    """Return a transcript that exercises every summary line type."""
    return [
        _entry(1, KIND_USER, text="First question about the wrench."),
        _entry(2, KIND_ASSISTANT, text="The wrench is a hand tool [file:3#1]."),
        _entry(3, KIND_USER, text="Second question about the timeline."),
        TranscriptEntry(
            id=4,
            kind=KIND_TOOL_RESULT,
            data={"tool": "read_file", "status": "ok"},
        ),
        TranscriptEntry(
            id=5,
            kind=KIND_PAGE_CONTEXT,
            data={"page_key": "wrench", "path": "/wrench.md"},
        ),
        _entry(6, KIND_ASSISTANT, text="The timeline remains sparse."),
    ]


def _counting_transcript(count: int = 12) -> list[TranscriptEntry]:
    """Alternate user and assistant entries with stable, searchable text."""
    entries: list[TranscriptEntry] = []
    for index in range(1, count + 1):
        if index % 2:
            entries.append(
                _entry(
                    index,
                    KIND_USER,
                    text=f"Question {index:02d} " + "x" * 40,
                )
            )
        else:
            entries.append(
                _entry(
                    index,
                    KIND_ASSISTANT,
                    text=f"Answer {index:02d} " + "y" * 40,
                )
            )
    return entries


def _provider_context() -> ProviderContext:
    """Build one provider request for the token-estimate ratio tests."""
    return ProviderContext(
        system_message={"role": "system", "content": "You are Apsor Archive."},
        tools=[],
        messages=[{"role": "user", "content": "x" * 300}],
        source_entry_ids=[1],
        cache_prefix_hash="hash",
    )


# Golden output for the representative transcript. Stored old compactions
# remain valid because the renderer reads only the XML envelope. Since
# archive-agent-v31 every earlier user request is listed first (mechanically,
# in order) and the latest one is carried verbatim and labelled at the end.
_LEGACY_SUMMARY = (
    "User: First question about the wrench.\n"
    "Assistant: The wrench is a hand tool [file:3#1]. citations=[file:3#1]\n"
    "User: Second question about the timeline.\n"
    "Tool read_file: ok\n"
    "Page context: wrench\n"
    "Assistant: The timeline remains sparse."
)
_LEGACY_CONTENT = (
    "<compaction>"
    '<user_requests count="1">'
    '<request n="1" entry_id="1">First question about the wrench.</request>'
    "</user_requests>"
    f"<summary>{_LEGACY_SUMMARY}</summary>"
    '<last_user_input label="Latest user request (verbatim)" entry_id="3">'
    "Second question about the timeline.</last_user_input>"
    "</compaction>"
)


def test_build_compaction_draft_preserves_the_golden_output() -> None:
    """The persisted compaction keeps its exact output and metadata."""
    draft = build_compaction_draft(
        _representative_transcript(),
        reason="manual",
        auto=False,
    )

    assert draft == EntryDraft(
        kind=KIND_COMPACTION,
        messages=[{"role": "user", "content": _LEGACY_CONTENT}],
        data={
            "reason": "manual",
            "summary_chars": len(_LEGACY_SUMMARY),
            "last_user_entry_id": 3,
            "user_request_entry_ids": [1],
            "user_request_count": 1,
            "source_entry_ids": [1, 2, 3, 4, 5, 6],
            "auto": False,
        },
    )



def test_summary_merges_consecutive_identical_tool_calls() -> None:
    """One run of same-tool, same-status results becomes one counted line."""
    entries = [
        _entry(1, KIND_USER, text="Compare three search results."),
        _tool_entry(2, "web_search", arguments={"query": "vLLM prefix caching"}),
        _tool_entry(3, "web_search", arguments={"query": "PagedAttention"}),
        _tool_entry(4, "web_search", arguments={"query": "continuous batching"}),
        _entry(5, KIND_ASSISTANT, text="The results agree."),
    ]

    summary = _summary_text(entries)

    assert summary.splitlines() == [
        "User: Compare three search results.",
        (
            "Tool web_search ×3: ok — "
            '"vLLM prefix caching" | "PagedAttention" | "continuous batching"'
        ),
        "Assistant: The results agree.",
    ]


def test_summary_does_not_merge_different_tools_statuses_or_errors() -> None:
    """A different tool, status, or error code always starts a new line."""
    entries = [
        _tool_entry(1, "web_search", arguments={"query": "first query"}),
        _tool_entry(
            2,
            "web_fetch",
            arguments={"url": "https://example.com/docs"},
        ),
        _tool_entry(
            3,
            "web_search",
            status="error",
            error_code="timeout",
            arguments={"query": "retry me"},
        ),
        _tool_entry(
            4,
            "web_search",
            status="error",
            error_code="timeout",
            arguments={"query": "retry me"},
        ),
        _tool_entry(5, "web_search", arguments={"query": "second query"}),
        _tool_entry(6, "web_search", status="rejected", arguments={"query": "x"}),
    ]

    assert _summary_text(entries).splitlines() == [
        'Tool web_search: ok — "first query"',
        'Tool web_fetch: ok — "https://example.com/docs"',
        "Tool web_search: error — code=timeout",
        "Tool web_search: error — code=timeout",
        'Tool web_search: ok — "second query"',
        'Tool web_search: rejected — "x"',
    ]


@pytest.mark.parametrize(
    ("tool", "arguments", "expected"),
    [
        ("web_search", {"query": "q"}, 'Tool web_search: ok — "q"'),
        ("search_knowledge", {"query": "q"}, 'Tool search_knowledge: ok — "q"'),
        ("history_message", {"id": 7}, "Tool history_message: ok — id=7"),
        (
            "web_fetch",
            {"url": "https://example.com/api"},
            'Tool web_fetch: ok — "https://example.com/api"',
        ),
        ("read_memory", {"id": 116}, "Tool read_memory: ok — id=116"),
        (
            "read_file",
            {"title": "notes.md"},
            'Tool read_file: ok — "notes.md"',
        ),
        (
            "calculate",
            {"expression": "12 * 3"},
            'Tool calculate: ok — "12 * 3"',
        ),
        ("render_plot", {"title": "Trend"}, 'Tool render_plot: ok — "Trend"'),
        (
            "present_resource",
            {"resource_type": "file", "resource_id": 42},
            "Tool present_resource: ok — file#42",
        ),
        (
            "save_memory",
            {"title": "Retire the old plan"},
            'Tool save_memory: ok — "Retire the old plan"',
        ),
        (
            "save_memory",
            {"content": "First line\nSecond line"},
            'Tool save_memory: ok — "First line"',
        ),
        (
            "read_timeline",
            {"start": "2026-01-01", "end": "2026-02-01"},
            'Tool read_timeline: ok — end="2026-02-01"',
        ),
    ],
)
def test_summary_tool_line_uses_a_concrete_primary_argument(
    tool: str,
    arguments: dict[str, Any],
    expected: str,
) -> None:
    """Known tools use their stable key; unknown tools sort their first scalar."""
    assert _summary_text([_tool_entry(1, tool, arguments=arguments)]) == expected


def test_summary_tool_line_deduplicates_and_caps_argument_values() -> None:
    """Duplicate values appear once and only three distinct values are shown."""
    entries = [
        _tool_entry(1, "web_search", arguments={"query": "same"}),
        _tool_entry(2, "web_search", arguments={"query": "same"}),
        _tool_entry(3, "web_search", arguments={"query": "one"}),
        _tool_entry(4, "web_search", arguments={"query": "two"}),
        _tool_entry(5, "web_search", arguments={"query": "three"}),
        _tool_entry(6, "web_search", arguments={"query": "four"}),
    ]

    assert _summary_text(entries) == (
        'Tool web_search ×6: ok — "same" | "one" | "two" | +2 more'
    )


def test_summary_omits_empty_assistant_lines() -> None:
    """An assistant step with no text leaves no placeholder line."""
    entries = [
        _entry(1, KIND_USER, text="Hello"),
        _entry(2, KIND_ASSISTANT, text=""),
        _entry(3, KIND_ASSISTANT, text="   "),
        _entry(4, KIND_ASSISTANT, text="Useful answer"),
    ]

    summary = _summary_text(entries)

    assert summary == "User: Hello\nAssistant: Useful answer"
    assert "(empty)" not in summary


def test_summary_tool_line_stays_within_the_item_cap() -> None:
    """Long concrete arguments are clipped to the per-item bound."""
    entries = [
        _tool_entry(
            index,
            "web_search",
            arguments={"query": f"{'x' * 1_000}-{index}"},
        )
        for index in range(1, 4)
    ]

    summary = _summary_text(entries)

    assert summary.startswith("Tool web_search ×3: ok — ")
    for line in summary.splitlines():
        assert len(line) <= MAX_SUMMARY_ITEM_CHARS


def test_summary_includes_thinking_only_when_reasoning_exists() -> None:
    """A provider reasoning trace becomes one bounded summary line."""
    entries = [
        _entry(1, KIND_USER, text="Hello"),
        _entry(
            2,
            KIND_ASSISTANT,
            text="Useful answer",
            data={"reasoning": "I checked the wrench first."},
        ),
        _entry(3, KIND_ASSISTANT, text="No reasoning here"),
    ]

    summary = _summary_text(entries)

    assert summary.splitlines() == [
        "User: Hello",
        "Assistant: Useful answer",
        "Thinking: I checked the wrench first.",
        "Assistant: No reasoning here",
    ]


def test_summary_omits_thinking_when_no_reasoning_was_returned() -> None:
    """No placeholder line appears for a completion without reasoning."""
    entries = [
        _entry(1, KIND_USER, text="Hello"),
        _entry(2, KIND_ASSISTANT, text="Useful answer"),
        _entry(3, KIND_ASSISTANT, text="Still no reasoning", data={"reasoning": ""}),
    ]

    summary = _summary_text(entries)

    assert "Thinking:" not in summary


def test_summary_clips_long_thinking_to_one_bounded_line() -> None:
    """The summary keeps only an orientation-sized reasoning prefix."""
    entries = [
        _entry(
            1,
            KIND_ASSISTANT,
            text="Answer",
            data={"reasoning": "長" * 5_000},
        )
    ]

    summary = _summary_text(entries)

    thinking_lines = [
        line for line in summary.splitlines() if line.startswith("Thinking: ")
    ]
    assert len(thinking_lines) == 1
    assert len(thinking_lines[0]) <= len("Thinking: ") + MAX_SUMMARY_THINKING_CHARS
    assert thinking_lines[0].endswith("…")


def test_summary_total_cap_still_applies_to_merged_tool_lines() -> None:
    """The configured summary cap bounds the rendered, grouped summary."""
    entries = [
        _tool_entry(index, "web_search", arguments={"query": f"query {index}"})
        for index in range(1, 30)
    ]

    summary = _summary_text(entries, max_summary_chars=120)

    assert len(summary) <= 120


def test_summary_does_not_merge_a_run_split_by_another_entry() -> None:
    """A user, assistant, page-context, reset, or compaction entry breaks a run."""
    entries = [
        _tool_entry(1, "web_search", arguments={"query": "first"}),
        _tool_entry(2, "web_search", arguments={"query": "second"}),
        _entry(3, KIND_USER, text="Pause."),
        _tool_entry(4, "web_search", arguments={"query": "third"}),
        _tool_entry(5, "web_search", arguments={"query": "fourth"}),
    ]

    assert _summary_text(entries).splitlines() == [
        'Tool web_search ×2: ok — "first" | "second"',
        "User: Pause.",
        'Tool web_search ×2: ok — "third" | "fourth"',
    ]


def test_summary_merges_only_the_selected_part_of_a_run() -> None:
    """A window that starts mid-run merges only the entries inside it."""
    entries = [
        _tool_entry(index, "web_search", arguments={"query": f"query {index}"})
        for index in range(1, 8)
    ]

    assert _summary_lines(entries[4:]) == [
        'Tool web_search ×3: ok — "query 5" | "query 6" | "query 7"',
    ]


def test_build_compaction_draft_never_calls_a_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Compaction has no provider seam, so every HTTP send is forbidden."""
    def _forbidden(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("compaction must not call a provider")

    async def _forbidden_async(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("compaction must not call a provider")

    monkeypatch.setattr(httpx.Client, "send", _forbidden)
    monkeypatch.setattr(httpx.AsyncClient, "send", _forbidden_async)
    # The openai SDK sends through httpx2.
    monkeypatch.setattr(httpx2.Client, "send", _forbidden)
    monkeypatch.setattr(httpx2.AsyncClient, "send", _forbidden_async)

    implicit = build_compaction_draft(
        _representative_transcript(),
        reason="manual",
        auto=False,
    )
    counted = build_compaction_draft(
        _counting_transcript(),
        reason="auto_context_threshold",
        auto=True,
    )

    assert implicit.messages
    assert counted.messages


def test_estimate_provider_context_tokens_uses_the_given_ratio() -> None:
    """A tighter ratio produces a larger estimate without a provider call."""
    context = _provider_context()

    default = estimate_provider_context_tokens(context)
    narrow = estimate_provider_context_tokens(context, chars_per_token=1.5)
    wide = estimate_provider_context_tokens(context, chars_per_token=6.0)

    assert narrow > default > wide
    assert default == estimate_provider_context_tokens(
        context,
        chars_per_token=float(CHARS_PER_ESTIMATED_TOKEN),
    )


def test_cjk_input_estimate_is_more_conservative_than_the_catalog_ratio() -> None:
    """A Chinese request must not be estimated at an English chars-per-token ratio."""
    ascii_context = ProviderContext(
        system_message={"role": "system", "content": "You are Apsor Archive."},
        tools=[],
        messages=[{"role": "user", "content": "x" * 600}],
        source_entry_ids=[1],
        cache_prefix_hash="hash",
    )
    chinese_context = ProviderContext(
        system_message={"role": "system", "content": "You are Apsor Archive."},
        tools=[],
        messages=[{"role": "user", "content": "這是一段中文對話內容。" * 50}],
        source_entry_ids=[1],
        cache_prefix_hash="hash",
    )

    ascii_estimate = estimate_provider_context_tokens(
        ascii_context,
        chars_per_token=3.0,
    )
    chinese_estimate = estimate_provider_context_tokens(
        chinese_context,
        chars_per_token=3.0,
    )
    chinese_chars = len(chinese_context.messages[0]["content"])

    # Pure ASCII keeps its historical estimate exactly.
    ascii_serialized = len(
        json.dumps(
            {
                "system": ascii_context.system_message,
                "tools": ascii_context.tools,
                "messages": ascii_context.messages,
            },
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            default=str,
        )
    )
    assert ascii_estimate == math.ceil(ascii_serialized / 3.0)

    # The CJK payload is roughly one token per character, not one per three.
    assert chinese_estimate > math.ceil(chinese_chars / 3.0)
    assert chinese_estimate >= math.ceil(chinese_chars / 1.7)
    assert chinese_estimate > ascii_estimate


def test_estimate_context_tokens_threads_the_ratio() -> None:
    """The entry estimate passes the catalog ratio to the context estimate."""
    entries = [_entry(1, KIND_USER, text="z" * 300)]

    default = estimate_context_tokens(entries)
    narrow = estimate_context_tokens(entries, chars_per_token=1.5)
    wide = estimate_context_tokens(entries, chars_per_token=6.0)

    assert narrow > default > wide


def test_estimate_context_tokens_keeps_the_usage_anchor() -> None:
    """A real provider usage figure still wins over a tiny char estimate."""
    entries = [
        _entry(1, KIND_USER, text="short"),
        TranscriptEntry(
            id=2,
            kind=KIND_ASSISTANT,
            messages=({"role": "assistant", "content": "ok"},),
            data={"usage": {"prompt_tokens": 9_000, "completion_tokens": 500}},
        ),
    ]

    assert estimate_context_tokens(entries, chars_per_token=1_000.0) == 9_500


@pytest.mark.parametrize("ratio", [0, -1.0])
def test_token_estimates_reject_non_positive_ratios(ratio: float) -> None:
    """A non-positive ratio would divide by zero or invert the estimate."""
    context = _provider_context()

    with pytest.raises(ValueError, match="chars_per_token"):
        estimate_provider_context_tokens(context, chars_per_token=ratio)
    with pytest.raises(ValueError, match="chars_per_token"):
        estimate_context_tokens(
            [_entry(1, KIND_USER, text="x")],
            chars_per_token=ratio,
        )
