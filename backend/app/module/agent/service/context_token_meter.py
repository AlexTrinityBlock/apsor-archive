"""Measure the active context: provider baseline plus an officially counted delta.

The compaction trigger and the ``<agent_status>`` block need the size of the
context the next request will carry. The measure is:

1. **Baseline.** The provider's own reported input count of the newest
   completed call in this context segment, when the endpoint and model about
   to answer are the ones that served it (``context_count_domain``).
2. **Delta.** Only the messages appended since that call, counted by the
   endpoint's official counter (``ContextTokenCounterProtocol``: the Anthropic
   token counting endpoint, or DeepSeek's published tokenizer), plus every
   image referenced since then at its pixel charge. An endpoint without an
   official counter (an OpenAI-compatible gateway, an unknown model) estimates
   the delta, and its total is never below the whole-request estimate: such a
   gateway may report only uncached input tokens, so its baseline alone is
   not trusted as the floor. The official providers' usage is trusted.
3. **No baseline** (the first call, a compaction rewrote the context, another
   endpoint or model served the last call): the whole request is counted
   officially where a counter exists, otherwise estimated.

A counter failure (network, timeout, a missing tokenizer file in a dev run)
falls back to the estimate, logs one WARNING per error type with the type name
only, and that counter is not asked again for the rest of the run (one meter
lives as long as one ``AgentService``, which drives one run). Counting never
fails a turn and never changes what is sent.

The whole-request count and the floor use the tools the request really
offers (``offered_tools``), not the stored snapshot, so tools withheld this
run are not counted.
"""

import hashlib
import json
import logging
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, replace
from typing import Any

from app.module.agent.domain.agent_domain import ProviderContext, TranscriptEntry
from app.module.agent.domain.compaction_domain import (
    estimate_messages_tokens,
    estimate_provider_context_tokens,
)
from app.module.agent.domain.context_count_domain import (
    AnsweringEndpoint,
    ContextCountPlan,
    context_count_plan,
    joined_slice,
)
from app.module.agent.protocol.chat_generator_protocol import ContextTokenCounterProtocol
from app.shared.phase_timer import PhaseTimer

logger = logging.getLogger(__name__)

# Returns the tool definitions a request built from ``context`` is sent with.
OfferedTools = Callable[[ProviderContext], Awaitable[list[dict[str, Any]]]]

# Counts are reused while the same content is measured again (the trigger, the
# status block, and the compaction turn all measure the same transcript).
_MEMO_SIZE = 32

SOURCE_EMPTY = "empty"
SOURCE_BASELINE = "baseline"
SOURCE_BASELINE_OFFICIAL = "baseline+official"
SOURCE_BASELINE_ESTIMATE = "baseline+estimate"
SOURCE_OFFICIAL = "official"
SOURCE_ESTIMATE = "estimate"


@dataclass(frozen=True)
class ContextMeasure:
    """The measured size of one active context, images included.

    ``source`` names how the number was made: a provider baseline with an
    empty, official, or estimated delta; an official whole count; or the
    estimate alone.
    """

    tokens: int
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
    """Measure contexts for one agent run; holds its memo and failure state."""

    def __init__(self) -> None:
        self._memo: OrderedDict[str, int] = OrderedDict()
        self._warned: set[str] = set()
        self._failed: list[ContextTokenCounterProtocol] = []
        # The agent step's timer: plan building is ``count_plan``, official
        # counter calls are ``count``. A fresh timer is set for every step.
        self.timer = PhaseTimer()

    async def measure(
        self,
        entries: Sequence[TranscriptEntry],
        *,
        counter: ContextTokenCounterProtocol | None,
        answering: AnsweringEndpoint,
        chars_per_token: float,
        keep_plot_run_id: int | None = None,
        use_baseline: bool = True,
        offered_tools: OfferedTools | None = None,
        vision_enabled: bool = True,
    ) -> ContextMeasure:
        """Measure the active context of ``entries`` (see the module docstring)."""
        if not entries:
            return ContextMeasure(tokens=0, source=SOURCE_EMPTY)
        with self.timer.phase("count_plan"):
            plan = context_count_plan(
                entries,
                answering=answering,
                keep_plot_run_id=keep_plot_run_id,
                use_baseline=use_baseline,
                vision_enabled=vision_enabled,
            )
        if offered_tools is not None:
            # The baseline was split on the stored snapshot (the prefix check);
            # only the whole count and the floor use the offered tools.
            offered = await offered_tools(plan.context)
            plan = replace(plan, context=replace(plan.context, tools=offered))
        model = answering.model or None
        if plan.baseline_tokens is not None:
            baseline = plan.baseline_tokens + plan.appended_image_tokens
            if not plan.appended:
                return ContextMeasure(tokens=baseline, source=SOURCE_BASELINE)
            delta = await self._count_appended(counter, model, plan.appended)
            if delta is not None:
                return ContextMeasure(tokens=baseline + delta, source=SOURCE_BASELINE_OFFICIAL)
            estimated = baseline + estimate_messages_tokens(
                plan.appended, chars_per_token=chars_per_token
            )
            return ContextMeasure(
                tokens=max(estimated, _whole_estimate(plan, chars_per_token)),
                source=SOURCE_BASELINE_ESTIMATE,
            )
        whole = await self._count_request(counter, model, plan.context)
        if whole is not None:
            return ContextMeasure(
                tokens=whole + plan.context_image_tokens, source=SOURCE_OFFICIAL
            )
        return ContextMeasure(
            tokens=_whole_estimate(plan, chars_per_token), source=SOURCE_ESTIMATE
        )

    async def measure_joined(
        self,
        entries: Sequence[TranscriptEntry],
        earlier: Sequence[TranscriptEntry],
        *,
        counter: ContextTokenCounterProtocol | None,
        model: str | None,
        chars_per_token: float,
        keep_plot_run_id: int | None = None,
        vision_enabled: bool = True,
    ) -> int | None:
        """Count only what ``entries`` adds to the context of ``earlier``.

        The compaction trigger asks how much new context joined since the
        newest boundary. Counting that slice once, with one source (the
        official counter, else the estimate), keeps a provider baseline on
        one side from being compared with an estimate on the other. ``None``
        when the earlier context is not a clean prefix.
        """
        with self.timer.phase("count_plan"):
            joined = joined_slice(
                entries,
                earlier,
                keep_plot_run_id=keep_plot_run_id,
                vision_enabled=vision_enabled,
            )
        if joined is None:
            return None
        if not joined.messages:
            return joined.image_tokens
        counted = await self._count_appended(counter, model, joined.messages)
        if counted is None:
            counted = estimate_messages_tokens(joined.messages, chars_per_token=chars_per_token)
        return counted + joined.image_tokens

    async def _count_appended(
        self,
        counter: ContextTokenCounterProtocol | None,
        model: str | None,
        messages: list[dict[str, Any]],
    ) -> int | None:
        if counter is None:
            return None
        with self.timer.phase("count_key"):
            key = _memo_key(counter, "appended", model, messages, None)
        return await self._official(
            counter, key, lambda: counter.count_appended_tokens(messages, model=model)
        )

    async def _count_request(
        self,
        counter: ContextTokenCounterProtocol | None,
        model: str | None,
        context: ProviderContext,
    ) -> int | None:
        if counter is None:
            return None
        messages = request_messages(context)
        with self.timer.phase("count_key"):
            key = _memo_key(counter, "request", model, messages, context.tools)
        return await self._official(
            counter,
            key,
            lambda: counter.count_input_tokens(messages, context.tools, model=model),
        )

    async def _official(
        self,
        counter: ContextTokenCounterProtocol,
        key: str,
        count: Callable[[], Awaitable[int | None]],
    ) -> int | None:
        """Run one official count, or return ``None`` to use the estimate."""
        if any(failed is counter for failed in self._failed):
            return None
        cached = self._memo.get(key)
        if cached is not None:
            self._memo.move_to_end(key)
            return cached
        try:
            with self.timer.phase("count"):
                value = await count()
        except Exception as exc:
            # Never fail the turn over a count; the estimate stands in, and
            # this counter is not asked again during this run.
            self._failed.append(counter)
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


def _whole_estimate(plan: ContextCountPlan, chars_per_token: float) -> int:
    """The character estimate of the whole request plus its referenced images."""
    return (
        estimate_provider_context_tokens(plan.context, chars_per_token=chars_per_token)
        + plan.context_image_tokens
    )


def _memo_key(
    counter: ContextTokenCounterProtocol,
    method: str,
    model: str | None,
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]] | None,
) -> str:
    payload = json.dumps(
        [id(counter), method, model or "", messages, tools],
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
