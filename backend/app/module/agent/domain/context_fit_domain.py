"""Fit a compaction's input into the compaction threshold.

A compaction after the provider rejected the context as too long must not be
sent on that same context. Its outbound copy is fitted instead: the longest
texts (tool results first, then other long messages) are shortened to a common
length, keeping their head and tail with a note in between, until the whole
fits the budget. The stored transcript never changes; only the copy sent to
the provider, and the carried copies of the turn's results after a boundary,
are shortened. Everything here is pure.
"""

from collections.abc import Sequence
from dataclasses import replace
from typing import Any

from app.module.agent.domain.agent_domain import (
    KIND_COMPACTION_REQUEST,
    KIND_TOOL_RESULT,
    KIND_USER,
    EntryDraft,
    TranscriptEntry,
)

# A shortened text keeps at least this many characters.
MIN_FITTED_CHARS = 200
_HEAD_SHARE = 2 / 3


def clip_middle(text: str, max_chars: int) -> str:
    """Keep the head and tail of ``text`` within ``max_chars``, with a note."""
    if len(text) <= max_chars:
        return text
    keep = max(MIN_FITTED_CHARS, max_chars)
    head = int(keep * _HEAD_SHARE)
    tail = keep - head
    omitted = len(text) - head - tail
    note = (
        f"\n[… {omitted:,} characters omitted here so the request fits the context; "
        "the stored text is whole …]\n"
    )
    return f"{text[:head]}{note}{text[-tail:] if tail > 0 else ''}"


def _water_level(sizes: Sequence[int], available: int) -> int:
    """The largest common length that makes ``sizes`` fit ``available``."""
    low, high = MIN_FITTED_CHARS, max(sizes, default=MIN_FITTED_CHARS)
    while low < high:
        middle = (low + high + 1) // 2
        if sum(min(size, middle) for size in sizes) <= available:
            low = middle
        else:
            high = middle - 1
    return low


def _message_chars(message: dict[str, Any]) -> int:
    content = message.get("content")
    if isinstance(content, str):
        return len(content)
    return len(str(content or "")) + len(str(message.get("tool_calls") or ""))


def _fit(
    groups: Sequence[Sequence[dict[str, Any]]],
    fittable: Sequence[bool],
    budget_chars: int,
) -> list[list[dict[str, Any]]]:
    """Shorten the string contents of the fittable groups so all fit the budget.

    Tool results (role ``tool``) are shortened first; only if they cannot make
    it fit are the other long fittable texts shortened too.
    """
    total = sum(_message_chars(message) for group in groups for message in group)
    result = [[dict(message) for message in group] for group in groups]
    if total <= budget_chars:
        return result
    for roles in ({"tool"}, {"tool", "user", "assistant"}):
        slots = [
            (group_index, message_index)
            for group_index, group in enumerate(result)
            if fittable[group_index]
            for message_index, message in enumerate(group)
            if message.get("role") in roles and isinstance(message.get("content"), str)
        ]
        if not slots:
            continue
        fixed = total - sum(len(result[g][m]["content"]) for g, m in slots)
        sizes = [len(result[g][m]["content"]) for g, m in slots]
        level = _water_level(sizes, max(0, budget_chars - fixed))
        for group_index, message_index in slots:
            message = result[group_index][message_index]
            message["content"] = clip_middle(message["content"], level)
        total = sum(_message_chars(message) for group in result for message in group)
        if total <= budget_chars:
            break
    return result


def fit_transcript(
    entries: Sequence[TranscriptEntry],
    *,
    budget_chars: int,
) -> list[TranscriptEntry]:
    """Return a copy of ``entries`` whose messages fit ``budget_chars``.

    The person's newest message and the compaction requests are never
    shortened: the first is what the turn answers, the second what the
    compaction turn must read whole.
    """
    newest_user = max(
        (entry.id for entry in entries if entry.kind == KIND_USER),
        default=None,
    )
    groups = [entry.messages for entry in entries]
    fittable = [
        entry.kind == KIND_TOOL_RESULT
        or (entry.kind not in {KIND_COMPACTION_REQUEST, KIND_USER})
        or (entry.kind == KIND_USER and entry.id != newest_user)
        for entry in entries
    ]
    fitted = _fit(groups, fittable, budget_chars)
    return [
        entry if tuple(messages) == entry.messages else replace(entry, messages=tuple(messages))
        for entry, messages in zip(entries, fitted, strict=True)
    ]


def fit_drafts(drafts: Sequence[EntryDraft], *, budget_chars: int) -> list[EntryDraft]:
    """Shorten carried tool results (only those) so the drafts fit the budget."""
    groups = [draft.messages for draft in drafts]
    fittable = [draft.kind == KIND_TOOL_RESULT for draft in drafts]
    fitted = _fit(groups, fittable, budget_chars)
    return [
        draft if list(messages) == list(draft.messages) else replace(draft, messages=messages)
        for draft, messages in zip(drafts, fitted, strict=True)
    ]


__all__ = ["MIN_FITTED_CHARS", "clip_middle", "fit_drafts", "fit_transcript"]
