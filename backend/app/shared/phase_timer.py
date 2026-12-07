"""Per-phase wall-clock timing for one operation's INFO log line.

A ``PhaseTimer`` adds up how long each named phase of one operation took and
renders the totals as ``<phase>_ms=<n>`` pairs, the archive's ``key=value``
log style. It only reads ``time.perf_counter``: no allocation per sample
beyond one dict entry per phase name, no I/O, and nothing it records ever
reaches a response, a tool result, or the model context.

Phases running concurrently (the search pools) are timed in their own
coroutines, so each phase is its own wall time and the phases of one line can
add up to more than the operation's total.
"""

import time
from collections.abc import Iterator
from contextlib import contextmanager


class PhaseTimer:
    """Add up the wall time of named phases; render them for one log line."""

    __slots__ = ("_phases", "_started")

    def __init__(self) -> None:
        self._started = time.perf_counter()
        self._phases: dict[str, float] = {}

    @contextmanager
    def phase(self, name: str) -> Iterator[None]:
        """Time the ``with`` body and add it to ``name`` (even when it raises)."""
        started = time.perf_counter()
        try:
            yield
        finally:
            self.add(name, time.perf_counter() - started)

    def add(self, name: str, seconds: float) -> None:
        """Add ``seconds`` to ``name``; a repeated phase accumulates."""
        self._phases[name] = self._phases.get(name, 0.0) + seconds

    def total_ms(self) -> int:
        """Milliseconds since the timer was created."""
        return int((time.perf_counter() - self._started) * 1000)

    def render(self) -> str:
        """``name_ms=n`` for every phase, in first-recorded order."""
        return " ".join(
            f"{name}_ms={int(seconds * 1000)}" for name, seconds in self._phases.items()
        )


__all__ = ["PhaseTimer"]
