"""Measure the active context: provider baseline plus an officially counted delta.

The compaction trigger and the ``<agent_status>`` block need the size of the
context the next request will carry. The measure is:

1. **Baseline.** The provider's own reported input count of the newest
   completed call in this context segment (``data.usage`` of that assistant
   entry; ``context_count_domain.reported_input_tokens``).
2. **Delta.** Only the messages appended since that call, counted by the
   endpoint's official counter (``ContextTokenCounterProtocol``: the Anthropic
   token counting endpoint, or DeepSeek's published tokenizer). An endpoint
   without one (an OpenAI-compatible gateway, an unknown model) uses the
   character estimate for the delta only.
3. **No baseline** (the first call, or the first call after a compaction
   rewrote the context): the whole request is counted officially where a
   counter exists, otherwise estimated.

A counter failure (network, timeout, a missing tokenizer file in a dev run)
falls back to the estimate for that count and logs one WARNING per error type
for this meter, with the type name only. Counting never fails a turn and never
changes what is sent.
"""

import hashlib
import json
import logging
from collections import OrderedDict
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from app.module.agent.domain.agent_domain import ProviderContext, TranscriptEntry
from app.module.agent.domain.compaction_domain import (
    estimate_messages_tokens,
    estimate_provider_context_tokens,
)
from app.module.agent.domain.context_count_domain import (
    appended_messages,
    context_count_plan,
)

logger = logging.getLogger(__name__)

# Counts are reused while the same content is measured again (the trigger, the
# status block, and the compaction turn all measure the same transcript).
_MEMO_SIZE = 32

SOURCE_EMPTY = "empty"
SOURCE_BASELINE_OFFICIAL = "baseline+official"
SOURCE_BASELINE_ESTIMATE = "baseline+estimate"
SOURCE_OFFICIAL = "official"
SOURCE_ESTIMATE = "estimate"


@dataclass(frozen=True)
class ContextMeasure:
    """The measured size of one active context.

    ``baseline_message_count`` is how many of the context's messages the
    provider-reported baseline already covers (0 without a baseline), so a
    caller that adds a per-image charge for an enriched request charges only
    the images appended after it. ``source`` names how the number was made,
    for logs only.
    """

    tokens: int
    baseline_message_count: int = 0
    source: str = SOURCE_ESTIMATE

    @property
    def measured(self) -> bool:
        """Whether a provider baseline or an official count stands behind it."""
        return self.source not in {SOURCE_ESTIMATE, SOURCE_EMPTY}


def request_messages(context: ProviderContext) -> list[dict[str, Any]]:
    """The message list ``complete_chat`` receives for ``context``, without the status block."""
    messages: list[dict[str, Any]] = []
    if context.system_message.get("content"):
        messages.append(context.system_message)
    messages.extend(context.messages)
    return messages


class ContextTokenMeter:
    """Measure contexts for one agent run; holds its memo and warning state."""

    def __init__(self) -> None:
        self._memo: OrderedDict[str, int] = OrderedDict()
        self._warned: set[str] = set()

    async def measure(
        self,
        entries: Sequence[TranscriptEntry],
        *,
        counter: object,
        model: str | None,
        chars_per_token: float,
    ) -> ContextMeasure:
        """Measure the active context of ``entries`` (see the module docstring)."""
        if not entries:
            return ContextMeasure(tokens=0, source=SOURCE_EMPTY)
        plan = context_count_plan(entries)
        if plan.baseline_tokens is not None:
            if not plan.appended:
                return ContextMeasure(
                    tokens=plan.baseline_tokens,
                    baseline_message_count=plan.baseline_message_count,
                    source=SOURCE_BASELINE_OFFICIAL,
                )
            delta = await self._official(
                counter, "count_appended_tokens", model, plan.appended, None
            )
            source = SOURCE_BASELINE_OFFICIAL
            if delta is None:
                delta = estimate_messages_tokens(plan.appended, chars_per_token=chars_per_token)
                source = SOURCE_BASELINE_ESTIMATE
            return ContextMeasure(
                tokens=plan.baseline_tokens + delta,
                baseline_message_count=plan.baseline_message_count,
                source=source,
            )
        whole = await self._official(
            counter,
            "count_input_tokens",
            model,
            request_messages(plan.context),
            plan.context.tools,
        )
        if whole is not None:
            return ContextMeasure(tokens=whole, source=SOURCE_OFFICIAL)
        return ContextMeasure(
            tokens=estimate_provider_context_tokens(
                plan.context, chars_per_token=chars_per_token
            ),
            source=SOURCE_ESTIMATE,
        )

    async def measure_joined(
        self,
        entries: Sequence[TranscriptEntry],
        earlier: Sequence[TranscriptEntry],
        *,
        counter: object,
        model: str | None,
        chars_per_token: float,
    ) -> int | None:
        """Count only what ``entries`` adds to the context of ``earlier``.

        The compaction trigger asks how much new context joined since the
        newest boundary. Counting that slice once, with one source (the
        official counter, else the estimate), keeps a provider baseline on
        one side from being compared with an estimate on the other. ``None``
        when the earlier context is not a clean prefix.
        """
        joined = appended_messages(entries, earlier)
        if joined is None:
            return None
        if not joined:
            return 0
        counted = await self._official(counter, "count_appended_tokens", model, joined, None)
        if counted is not None:
            return counted
        return estimate_messages_tokens(joined, chars_per_token=chars_per_token)

    async def _official(
        self,
        counter: object,
        method: str,
        model: str | None,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
    ) -> int | None:
        """Run one official count, or return ``None`` to use the estimate."""
        count = getattr(counter, method, None)
        if count is None:
            return None
        key = _memo_key(method, model, messages, tools)
        cached = self._memo.get(key)
        if cached is not None:
            self._memo.move_to_end(key)
            return cached
        try:
            if tools is None:
                value = await count(messages, model=model)
            else:
                value = await count(messages, tools, model=model)
        except Exception as exc:
            # Never fail the turn over a count; the estimate stands in.
            name = type(exc).__name__
            if name not in self._warned:
                self._warned.add(name)
                logger.warning(
                    "official context token count failed; using the estimate error=%s",
                    name,
                )
            return None
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            return None
        self._memo[key] = value
        if len(self._memo) > _MEMO_SIZE:
            self._memo.popitem(last=False)
        return value


def _memo_key(
    method: str,
    model: str | None,
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]] | None,
) -> str:
    payload = json.dumps(
        [method, model or "", messages, tools],
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


__all__ = [
    "ContextMeasure",
    "ContextTokenMeter",
    "request_messages",
]
