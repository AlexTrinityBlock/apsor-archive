"""Split the active context into a provider-reported baseline and a delta.

The compaction trigger measures the active context as the provider's own
reported input count for the newest completed model call in this context
segment (the baseline) plus only the content appended since that call (the
delta). This module is pure: it finds the baseline and identifies the delta
messages and images; the agent service counts the delta with the endpoint's
official counter or, without one, with the character estimate.

A baseline describes one endpoint and one model. It is used only when the
newest completed call was answered by the endpoint and model about to answer
now (``served_by`` on the assistant entry); after a backup took over, a model
escalation, or a reassignment, there is no baseline and the whole request is
counted.

The delta is identified structurally, never by re-rendering: the context is
append-only, so the messages built from the entries before the baseline's
assistant reply must be a byte-identical prefix of the messages built from the
whole transcript. When they are not (a companion's first reply wraps earlier
replies with speaker labels, or a boundary moved), there is no usable
baseline and the whole request is counted instead.

Images are never in the transcript as bytes: a pasted chat image and an image
``read_file`` result are references that are materialized at call time. The
delta therefore charges every image referenced after the baseline by its pixel
size (``estimate_image_tokens``); images before it are in the baseline.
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
from app.module.agent.domain.chat_file_domain import stored_chat_files, with_chat_file_text
from app.module.agent.domain.context_domain import active_start_entry_id, build_context
from app.module.agent.domain.image_tokens_domain import estimate_image_tokens
from app.module.agent.domain.tool_image_domain import tool_image_ref

# The assistant-entry ``data`` key naming the endpoint and model that answered.
SERVED_BY_KEY = "served_by"


@dataclass(frozen=True)
class AnsweringEndpoint:
    """The endpoint and model a call is about to be sent to (or was served by).

    ``endpoint`` is the chain entry name of the endpoint row (slot, role, row
    id, provider; never a key or URL), ``model`` the model it was asked for.
    """

    endpoint: str
    model: str

    @property
    def provider(self) -> str | None:
        """The provider kind named in the chain entry name, if it names one.

        Entry names end in ``:row=<id>:<provider>``; anything else (a test
        fake, an older entry) names no provider.
        """
        head, _, provider = self.endpoint.rpartition(":")
        if ":row=" not in f":{head}" or not provider or provider == "None":
            return None
        return provider

    def to_data(self) -> dict[str, str]:
        """Return the copy stored under ``data.served_by``."""
        return {"endpoint": self.endpoint, "model": self.model}

    @classmethod
    def from_data(cls, value: object) -> "AnsweringEndpoint | None":
        if not isinstance(value, Mapping):
            return None
        endpoint = value.get("endpoint")
        model = value.get("model")
        if not isinstance(endpoint, str) or not isinstance(model, str):
            return None
        return cls(endpoint=endpoint, model=model)


@dataclass(frozen=True)
class ContextCountPlan:
    """What to count for one active context.

    ``context`` is the whole request (system message, tools, messages) and
    ``context_image_tokens`` the pixel charge of every image it references.
    ``baseline_tokens`` is the provider-reported input count of the newest
    completed call, or ``None`` when there is none usable (the first call, a
    compaction rewrote the context, another endpoint or model answered it, or
    the prefix check failed). ``appended`` holds the messages added since that
    call, starting with that call's own reply, and ``appended_image_tokens``
    the images referenced by those entries.
    """

    context: ProviderContext
    context_image_tokens: int = 0
    baseline_tokens: int | None = None
    appended: list[dict[str, Any]] = field(default_factory=list)
    appended_image_tokens: int = 0


@dataclass(frozen=True)
class JoinedSlice:
    """The messages and referenced images one context adds to an earlier one."""

    messages: list[dict[str, Any]]
    image_tokens: int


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
    answering: AnsweringEndpoint,
) -> tuple[TranscriptEntry, int] | None:
    """Return the newest completed reply of the active segment and its input count.

    Error replies, cancelled or aborted steps, and steps without a positive
    reported input count are skipped. The newest completed reply is the only
    candidate: when another endpoint or model answered it (``served_by``
    missing or different), there is no baseline.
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
        tokens = reported_input_tokens(usage) if isinstance(usage, dict) else 0
        if tokens <= 0:
            continue
        if AnsweringEndpoint.from_data(data.get(SERVED_BY_KEY)) != answering:
            return None
        return entry, tokens
    return None


def context_count_plan(
    entries: Sequence[TranscriptEntry],
    *,
    answering: AnsweringEndpoint,
    keep_plot_run_id: int | None = None,
    use_baseline: bool = True,
    vision_enabled: bool = True,
) -> ContextCountPlan:
    """Return the baseline and the appended messages for one active context.

    ``keep_plot_run_id`` renders the context exactly as ``_context_for_step``
    does. ``use_baseline=False`` counts the whole request, for a context that
    is shortened before it is sent (the baseline would describe another text).
    """
    ordered = with_chat_file_text(sorted(entries, key=lambda entry: entry.id))
    context = build_context(ordered, keep_plot_run_id=keep_plot_run_id)
    active = _active_entries(ordered)
    plan = ContextCountPlan(
        context=context,
        context_image_tokens=referenced_image_tokens(active, vision_enabled=vision_enabled),
    )
    reported = latest_reported_call(ordered, answering) if use_baseline else None
    if reported is None:
        return plan
    baseline_entry, tokens = reported
    # The request that produced the baseline reply: every entry before it,
    # rendered with the same speaker log as the whole context.
    prefix = build_context(
        ordered,
        cutoff_entry_id=baseline_entry.id - 1,
        keep_plot_run_id=keep_plot_run_id,
        speaker_log=ordered,
    )
    appended = messages_after_prefix(context, prefix)
    if appended is None:
        return plan
    return ContextCountPlan(
        context=context,
        context_image_tokens=plan.context_image_tokens,
        baseline_tokens=tokens,
        appended=appended,
        appended_image_tokens=referenced_image_tokens(
            [entry for entry in active if entry.id >= baseline_entry.id],
            vision_enabled=vision_enabled,
        ),
    )


def joined_slice(
    entries: Sequence[TranscriptEntry],
    earlier: Sequence[TranscriptEntry],
    *,
    keep_plot_run_id: int | None = None,
    vision_enabled: bool = True,
) -> JoinedSlice | None:
    """Return what ``entries`` adds to the context of its subset ``earlier``.

    For the compaction trigger ``earlier`` is the boundary and the copies it
    carried. ``None`` when the earlier context is not a clean prefix.
    """
    ordered = with_chat_file_text(sorted(entries, key=lambda entry: entry.id))
    whole = build_context(ordered, keep_plot_run_id=keep_plot_run_id)
    prefix = build_context(
        with_chat_file_text(earlier),
        keep_plot_run_id=keep_plot_run_id,
        speaker_log=ordered,
    )
    messages = messages_after_prefix(whole, prefix)
    if messages is None:
        return None
    earlier_ids = {entry.id for entry in earlier}
    return JoinedSlice(
        messages=messages,
        image_tokens=referenced_image_tokens(
            [entry for entry in _active_entries(ordered) if entry.id not in earlier_ids],
            vision_enabled=vision_enabled,
        ),
    )


def messages_after_prefix(
    whole: ProviderContext,
    prefix: ProviderContext,
) -> list[dict[str, Any]] | None:
    """Return ``whole``'s messages after ``prefix``, or ``None`` when it is no prefix.

    The system message and tools must match too: the append-only context only
    ever adds messages after what an earlier request carried.
    """
    count = len(prefix.messages)
    if (
        prefix.system_message != whole.system_message
        or prefix.tools != whole.tools
        or whole.messages[:count] != prefix.messages
    ):
        return None
    return list(whole.messages[count:])


def referenced_image_tokens(
    entries: Sequence[TranscriptEntry],
    *,
    vision_enabled: bool = True,
) -> int:
    """Charge every chat-file image and ``read_file`` image the entries reference.

    Each is charged by its stored pixel size, as the status block charges an
    inline data URL; the bytes are never read for counting. A model without
    vision is sent a short note instead of the image, so nothing is charged.
    """
    if not vision_enabled:
        return 0
    total = 0
    for entry in entries:
        for width, height in _attachment_sizes(entry):
            total += estimate_image_tokens(width, height)
        ref = tool_image_ref(entry)
        if ref is not None:
            total += estimate_image_tokens(ref.width, ref.height)
    return total


def _attachment_sizes(entry: TranscriptEntry) -> list[tuple[int, int]]:
    """Return the rendition sizes of the images a message's files showed."""
    return [
        (item.image_ref.width, item.image_ref.height)
        for item in stored_chat_files(entry)
        if item.file_id is not None and item.image_ref is not None
    ]


def _active_entries(ordered: Sequence[TranscriptEntry]) -> list[TranscriptEntry]:
    start = active_start_entry_id(ordered)
    if start is None:
        return []
    return [entry for entry in ordered if entry.id >= start]


def _int_value(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        return 0
    return max(0, value)


__all__ = [
    "SERVED_BY_KEY",
    "AnsweringEndpoint",
    "ContextCountPlan",
    "JoinedSlice",
    "context_count_plan",
    "joined_slice",
    "latest_reported_call",
    "messages_after_prefix",
    "referenced_image_tokens",
    "reported_input_tokens",
]
