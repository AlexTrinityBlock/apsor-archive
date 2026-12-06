"""Shared response and deadline rules for the chat provider clients.

A provider call is *normal* only when the endpoint answers with a 2xx status
and a well-formed body or stream. Everything else is a provider failure that
an account's backup endpoint may take over (see ``fallbacks.py``).

httpx applies ``timeout_seconds`` to connect, write, pool, and each individual
read. That bounds a silent connection, but not an endpoint that keeps the
connection alive without making progress: DeepSeek writes blank keep-alive
lines to a queued non-streaming request and ``: keep-alive`` comments to a
queued stream, and Anthropic sends ``ping`` events. Two extra bounds close
that gap:

* a non-streaming call has a total deadline of
  ``timeout_seconds * NON_STREAM_DEADLINE_FACTOR``;
* a stream fails once no content event arrived for ``timeout_seconds``, even
  while keep-alives continue (:class:`StreamIdleWatch`).

httpx clients raise ``httpx.ReadTimeout`` (Anthropic: ``TimeoutError``) and classify them like an
ordinary read timeout.
"""

import time

import httpx

# A non-streaming completion may legitimately take longer than one read
# timeout (a long JSON extraction or a capped vision answer), so the total
# bound is a multiple of the per-read timeout rather than equal to it.
NON_STREAM_DEADLINE_FACTOR = 5


def is_success_status(status_code: int) -> bool:
    """Return whether an HTTP status is a normal (2xx) provider answer."""
    return 200 <= status_code < 300


def retry_after_seconds(value: str | None) -> float | None:
    """Parse a ``Retry-After`` header given in seconds; dates are ignored."""
    if not value:
        return None
    try:
        seconds = float(value.strip())
    except ValueError:
        return None
    return seconds if 0 <= seconds < 86_400 else None


def non_stream_deadline(timeout_seconds: float) -> float:
    """Return the total deadline for one non-streaming provider call."""
    return max(1.0, float(timeout_seconds)) * NON_STREAM_DEADLINE_FACTOR


def deadline_timeout() -> httpx.ReadTimeout:
    """Build the timeout raised when a non-streaming deadline expires."""
    return httpx.ReadTimeout("total request deadline exceeded")


class StreamIdleWatch:
    """Fail a stream that only sends keep-alives for longer than the timeout."""

    def __init__(self, timeout_seconds: float) -> None:
        self._limit = max(1.0, float(timeout_seconds))
        self._last_progress = time.monotonic()

    def progress(self) -> None:
        """Record that a content event (not a keep-alive) arrived."""
        self._last_progress = time.monotonic()

    def check(self) -> None:
        """Raise ``httpx.ReadTimeout`` once the stream has been idle too long."""
        if time.monotonic() - self._last_progress > self._limit:
            raise httpx.ReadTimeout("stream made no progress within the timeout")


__all__ = [
    "NON_STREAM_DEADLINE_FACTOR",
    "StreamIdleWatch",
    "deadline_timeout",
    "is_success_status",
    "non_stream_deadline",
    "retry_after_seconds",
]
