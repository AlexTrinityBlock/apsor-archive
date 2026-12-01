"""Consumer-owned contract for the auxiliary-model compaction summary."""

from typing import Protocol


class CompactionSummarizerProtocol(Protocol):
    """Writes the ``<summary>`` of a persisted compaction.

    The composition root binds it to the account's auxiliary chat endpoint,
    metered against the account's chat allowance. ``summarize`` returns the
    model's text or raises ``CompactionSummaryUnavailableError`` with a reason
    (not configured, quota, provider error, empty); the agent service then
    falls back to the deterministic summary.
    """

    @property
    def model_name(self) -> str:
        """The auxiliary model name, recorded with the compaction entry."""
        ...

    async def summarize(self, system_prompt: str, user_prompt: str, *, max_tokens: int) -> str:
        """Return the summary text for one compaction."""
        ...


__all__ = ["CompactionSummarizerProtocol"]
