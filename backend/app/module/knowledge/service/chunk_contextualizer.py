"""Generate retrieval context for file chunks with the auxiliary chat model.

One short context (at most 100 output tokens) is generated per file chunk
from the document path, up to two chunks before and two after, and the chunk
itself; a single-chunk file gets a document-summary context instead. The
contexts are stored beside the untouched chunk text and prepended to it for
embedding and lexical reranking (see ``contextual_retrieval_domain``).

Context generation is best effort. An unconfigured auxiliary slot, a spent
chat allowance, or a provider failure after bounded retries leaves the
chunk's context ``None``: the chunk is embedded as plain text exactly as
before, and ``apsor-archive recontextualize`` can fill it in later. It never
fails an ingestion.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass

from app.module.knowledge.domain.contextual_retrieval_domain import (
    CONTEXT_MAX_OUTPUT_TOKENS,
    build_context_prompt,
    clean_context,
    context_window,
)
from app.module.knowledge.exception.domain_error import (
    AiNotConfiguredError,
    AiProviderError,
    ChatUsageLimitExceededError,
)
from app.module.knowledge.protocol.text_generator_protocol import (
    BriefTextGeneratorProtocol,
)

logger = logging.getLogger(__name__)

ContextProgress = Callable[[int, int], Awaitable[None]]

# Stop calling the provider for the rest of a file after this many chunks in a
# row failed every attempt: the endpoint is down, and the remaining chunks
# would only repeat the same failures.
_MAX_CONSECUTIVE_FAILURES = 3


@dataclass(frozen=True)
class ContextualizeResult:
    """Contexts aligned with the input chunks plus counters for logs."""

    contexts: list[str | None]
    generated: int
    failed: int
    skipped: int
    # Why generation stopped early, if it did: ``allowance`` (the account's
    # chat allowance is spent) or ``not_configured`` (no auxiliary model).
    aborted_reason: str | None = None


class _Abort(Exception):
    """Stop the remaining calls for this file (allowance spent, no model)."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class ChunkContextualizer:
    """Bounded, retrying per-chunk context generation for one owner."""

    def __init__(
        self,
        generator: BriefTextGeneratorProtocol,
        *,
        user_id: int,
        semaphore: asyncio.Semaphore | None = None,
        concurrency: int = 4,
        max_attempts: int = 3,
        retry_seconds: float = 1.0,
        max_chunks: int = 500,
    ) -> None:
        self.generator = generator
        self.user_id = user_id
        self._slots = semaphore or asyncio.Semaphore(max(1, concurrency))
        self.max_attempts = max(1, max_attempts)
        self.retry_seconds = max(0.0, retry_seconds)
        self.max_chunks = max(0, max_chunks)

    @property
    def configured(self) -> bool:
        return bool(self.generator.configured)

    async def contextualize(
        self,
        document_path: str,
        contents: Sequence[str],
        *,
        targets: Sequence[int] | None = None,
        progress: ContextProgress | None = None,
    ) -> ContextualizeResult:
        """Return one context (or ``None``) per chunk in ``contents``.

        ``contents`` is the whole file in chunk order, because every window
        needs its neighbours. ``targets`` limits generation to those zero-based
        positions (the re-contextualize path); by default every chunk is a
        target. ``progress`` receives ``(done, total)`` over the targets.
        """
        total_chunks = len(contents)
        contexts: list[str | None] = [None] * total_chunks
        positions = (
            sorted({p for p in targets if 0 <= p < total_chunks})
            if targets is not None
            else list(range(total_chunks))
        )
        if not positions:
            return ContextualizeResult(contexts, 0, 0, 0)
        if not self.configured:
            logger.info(
                "Contextual retrieval skipped: no auxiliary chat model user_id=%s",
                self.user_id,
            )
            return ContextualizeResult(
                contexts, 0, 0, len(positions), aborted_reason="not_configured"
            )
        if total_chunks > self.max_chunks:
            logger.info(
                "Contextual retrieval skipped: %d chunks exceed the per-file "
                "limit of %d user_id=%s",
                total_chunks,
                self.max_chunks,
                self.user_id,
            )
            return ContextualizeResult(contexts, 0, 0, len(positions))

        state = {"done": 0, "failed": 0, "consecutive": 0}
        abort_reasons: list[str] = []
        aborted = asyncio.Event()
        progress_lock = asyncio.Lock()

        async def run(position: int) -> None:
            if aborted.is_set():
                return
            window = context_window(contents, position)
            system_prompt, user_prompt = build_context_prompt(document_path, window)
            try:
                context = await self._generate(system_prompt, user_prompt, aborted)
            except _Abort as abort:
                abort_reasons.append(abort.reason)
                aborted.set()
                context = None
            if context is None and not aborted.is_set():
                state["failed"] += 1
                state["consecutive"] += 1
                if state["consecutive"] >= _MAX_CONSECUTIVE_FAILURES:
                    logger.warning(
                        "Contextual retrieval stopped for this file after %d "
                        "consecutive failures user_id=%s",
                        state["consecutive"],
                        self.user_id,
                    )
                    aborted.set()
            elif context is not None:
                state["consecutive"] = 0
            contexts[position] = context
            async with progress_lock:
                state["done"] += 1
                if progress is not None:
                    await progress(state["done"], len(positions))

        tasks = [asyncio.create_task(run(position)) for position in positions]
        try:
            await asyncio.gather(*tasks)
        except BaseException:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            raise
        generated = sum(1 for p in positions if contexts[p] is not None)
        skipped = len(positions) - generated - state["failed"]
        if generated < len(positions):
            logger.warning(
                "Contextual retrieval left %d of %d chunk(s) without context "
                "(failed=%d skipped=%d) user_id=%s; recontextualize can fill them",
                len(positions) - generated,
                len(positions),
                state["failed"],
                skipped,
                self.user_id,
            )
        return ContextualizeResult(
            contexts,
            generated,
            state["failed"],
            skipped,
            aborted_reason=abort_reasons[0] if abort_reasons else None,
        )

    async def _generate(
        self,
        system_prompt: str,
        user_prompt: str,
        aborted: asyncio.Event,
    ) -> str | None:
        attempt = 1
        while True:
            if aborted.is_set():
                return None
            try:
                async with self._slots:
                    completion = await self.generator.complete_brief(
                        system_prompt,
                        user_prompt,
                        max_tokens=CONTEXT_MAX_OUTPUT_TOKENS,
                    )
                return clean_context(completion.text)
            except (AiNotConfiguredError, ChatUsageLimitExceededError) as exc:
                logger.warning(
                    "Contextual retrieval stopped: %s user_id=%s",
                    type(exc).__name__,
                    self.user_id,
                )
                reason = "not_configured"
                if isinstance(exc, ChatUsageLimitExceededError):
                    reason = "allowance"
                raise _Abort(reason) from exc
            except AiProviderError as exc:
                # A 2xx with an empty answer (typically reasoning that spent
                # the 100-token cap) will not improve on retry.
                retryable = exc.retryable and not (
                    exc.status_code is not None and exc.status_code < 400
                )
                if not retryable or attempt >= self.max_attempts:
                    logger.warning(
                        "Context generation failed after %d attempt(s) "
                        "status=%s user_id=%s",
                        attempt,
                        exc.status_code,
                        self.user_id,
                    )
                    return None
            except Exception:
                if attempt >= self.max_attempts:
                    logger.warning(
                        "Context generation failed after %d attempt(s) user_id=%s",
                        attempt,
                        self.user_id,
                        exc_info=True,
                    )
                    return None
            delay = self.retry_seconds * (2 ** (attempt - 1))
            if delay > 0:
                await asyncio.sleep(delay)
            attempt += 1


__all__ = ["ChunkContextualizer", "ContextualizeResult"]
