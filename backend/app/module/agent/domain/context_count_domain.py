"""Split the active context into a provider-reported baseline and a delta.

The compaction trigger measures the active context as the provider's own
reported input count for the newest completed model call in this context
segment (the baseline) plus only the content appended since that call (the
delta). This module is pure: it finds the baseline and identifies the delta
messages; the agent service counts the delta with the endpoint's official
counter or, without one, with the character estimate.

The delta is identified structurally, never by re-rendering: the context is
append-only, so the messages built from the entries before the baseline's
assistant reply must be a byte-identical prefix of the messages built from the
whole transcript. When they are not (a companion's first reply wraps earlier
replies with speaker labels, or a boundary moved), there is no usable
baseline and the whole request is counted instead.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from app.module.agent.domain.agent_domain import (
    ERROR_FINISH_REASONS,
    KIND_ASSISTANT,
    ProviderContext,
    TranscriptEntry,
)
from app.module.agent.domain.context_domain import active_start_entry_id, build_context


@dataclass(frozen=True)
class ContextCountPlan:
    """What to count for one active context.

    ``context`` is the whole request (system message, tools, messages).
    ``baseline_tokens`` is the provider-reported input count of the newest
    completed call in this segment, or ``None`` when there is none (the first
    call, or the first call after a compaction rewrote the context).
    ``appended`` holds the messages added since that call, starting with that
    call's own reply; ``baseline_message_count`` is how many of
    ``context.messages`` the baseline already covers.
    """

    context: ProviderContext
    baseline_tokens: int | None = None
    baseline_entry_id: int | None = None
    baseline_message_count: int = 0
    appended: list[dict[str, Any]] = field(default_factory=list)


def reported_input_tokens(usage: Mapping[str, Any]) -> int:
    """Return the provider-reported input tokens of one completed call.

    Both adapters store ``prompt_tokens`` as the whole input: DeepSeek reports
    cache hits and misses inside it, and the Anthropic adapter sums
    ``input_tokens``, ``cache_creation_input_tokens``, and
    ``cache_read_input_tokens`` into it. A usage record without
    ``prompt_tokens`` falls back to that same Anthropic sum.
    """
    prompt = _int_value(usage.get("prompt_tokens"))
    if prompt > 0:
        return prompt
    return (
        _int_value(usage.get("input_tokens"))
        + _int_value(usage.get("cache_creation_input_tokens"))
        + _int_value(usage.get("cache_read_input_tokens"))
    )


def latest_reported_call(
    entries: Sequence[TranscriptEntry],
) -> tuple[TranscriptEntry, int] | None:
    """Return the newest completed assistant entry in the active segment and its input count.

    Error replies, cancelled or aborted steps, and steps without a positive
    reported input count are skipped, the same rules the estimate's usage
    anchor always used.
    """
    ordered = sorted(entries, key=lambda entry: entry.id)
    start = active_start_entry_id(ordered)
    if start is None:
        return None
    for entry in reversed(ordered):
        if entry.id < start:
            break
        if entry.kind != KIND_ASSISTANT:
            continue
        data = entry.data if isinstance(entry.data, dict) else {}
        if data.get("error"):
            continue
        finish_reason = data.get("finish_reason")
        if isinstance(finish_reason, str) and finish_reason.lower() in ERROR_FINISH_REASONS:
            continue
        usage = data.get("usage")
        if not isinstance(usage, dict):
            continue
        tokens = reported_input_tokens(usage)
        if tokens > 0:
            return entry, tokens
    return None


def context_count_plan(entries: Sequence[TranscriptEntry]) -> ContextCountPlan:
    """Return the baseline and the appended messages for one active context."""
    ordered = sorted(entries, key=lambda entry: entry.id)
    context = build_context(ordered)
    reported = latest_reported_call(ordered)
    if reported is None:
        return ContextCountPlan(context=context)
    baseline_entry, tokens = reported
    # The request that produced the baseline reply: every entry before it,
    # rendered with the same speaker log as the whole context.
    prefix = build_context(
        ordered,
        cutoff_entry_id=baseline_entry.id - 1,
        speaker_log=ordered,
    )
    count = len(prefix.messages)
    if (
        prefix.system_message != context.system_message
        or prefix.tools != context.tools
        or context.messages[:count] != prefix.messages
    ):
        return ContextCountPlan(context=context)
    return ContextCountPlan(
        context=context,
        baseline_tokens=tokens,
        baseline_entry_id=baseline_entry.id,
        baseline_message_count=count,
        appended=list(context.messages[count:]),
    )


def appended_messages(
    entries: Sequence[TranscriptEntry],
    earlier: Sequence[TranscriptEntry],
) -> list[dict[str, Any]] | None:
    """Return the messages ``entries`` adds to the context of ``earlier``.

    ``earlier`` is a subset of ``entries`` (for the compaction trigger, the
    boundary and the copies it carried). Its context must be a prefix of the
    whole context, with the same system message and tools; otherwise there is
    no clean slice and ``None`` is returned.
    """
    ordered = sorted(entries, key=lambda entry: entry.id)
    whole = build_context(ordered)
    prefix = build_context(earlier, speaker_log=ordered)
    count = len(prefix.messages)
    if (
        prefix.system_message != whole.system_message
        or prefix.tools != whole.tools
        or whole.messages[:count] != prefix.messages
    ):
        return None
    return list(whole.messages[count:])


def _int_value(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        return 0
    return max(0, value)


__all__ = [
    "ContextCountPlan",
    "appended_messages",
    "context_count_plan",
    "latest_reported_call",
    "reported_input_tokens",
]
