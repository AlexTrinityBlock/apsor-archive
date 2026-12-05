"""Shared vocabulary of model-written compaction summaries.

A compaction's ``<summary>`` is written by the main agent itself in a
compaction turn (``self_compaction_domain``). Compactions stored before that
were written by a separate auxiliary-model summariser
(``summary_source = 'auxiliary_model'``); they stay readable, searchable, and
rendered as before, and nothing here rewrites them. Only the summary comes
from a model: the ordered log of earlier user requests and the verbatim latest
request are still copied by code (``compaction_domain``). Everything here is
pure.
"""

import re
from html import unescape

from app.module.agent.domain.agent_domain import TranscriptEntry
from app.module.agent.domain.xml_domain import clip

# Recorded in the compaction entry's ``data.summary_source``. ``agent`` is the
# main agent's own handoff note; ``auxiliary_model`` marks summaries written by
# the retired auxiliary summariser, which stay searchable.
SUMMARY_SOURCE_AGENT = "agent"
SUMMARY_SOURCE_MODEL = "auxiliary_model"
SUMMARY_SOURCE_DETERMINISTIC = "deterministic"
# The model-written summary sources the history index windows.
SEARCHABLE_SUMMARY_SOURCES = (SUMMARY_SOURCE_AGENT, SUMMARY_SOURCE_MODEL)
# Recorded in ``data.summary_fallback`` (and ``data.fallback_reason``) when the
# agent produced no usable handoff note and the system kept the previous
# summary and the most recent turns instead. ``not_configured`` and
# ``nothing_to_summarize`` also appear on older auxiliary-model compactions.
FALLBACK_NOT_CONFIGURED = "not_configured"
FALLBACK_QUOTA = "quota"
FALLBACK_PROVIDER_ERROR = "provider_error"
FALLBACK_TIMEOUT = "timeout"
FALLBACK_EMPTY = "empty"
FALLBACK_STOPPED = "stopped"
FALLBACK_TOO_LONG = "too_long"
FALLBACK_NOTHING_TO_SUMMARIZE = "nothing_to_summarize"
# The note was cut off at the output cap, withheld by a content filter, or
# refused by the model.
FALLBACK_OUTPUT_LIMIT = "output_limit"
FALLBACK_CONTENT_FILTER = "content_filter"
FALLBACK_REFUSAL = "refusal"
FALLBACK_REASONS = frozenset(
    {
        FALLBACK_OUTPUT_LIMIT,
        FALLBACK_CONTENT_FILTER,
        FALLBACK_REFUSAL,
        FALLBACK_NOT_CONFIGURED,
        FALLBACK_QUOTA,
        FALLBACK_PROVIDER_ERROR,
        FALLBACK_TIMEOUT,
        FALLBACK_EMPTY,
        FALLBACK_STOPPED,
        FALLBACK_TOO_LONG,
        FALLBACK_NOTHING_TO_SUMMARIZE,
    }
)

# Fixed section headings, in order. They stay in English whatever language the
# summary is written in, so code and the next model can find each part.
SUMMARY_SECTIONS = (
    "Goal and completion criteria",
    "Decisions and constraints",
    "Progress and results",
    "Dead ends",
    "Open questions",
    "Next steps",
)

# A display summary carries attributes (``view``, ``full_summary_ids``); an
# older summary has none.
_SUMMARY_ELEMENT = re.compile(r"<summary(?:\s[^>]*)?>(.*?)</summary>", re.S)


def fit_model_summary(text: str, max_chars: int) -> tuple[str, bool]:
    """Strip a model summary and apply the full-summary hard ceiling.

    ``max_chars`` is the runaway ceiling (``full_summary_max_chars``), not the
    display target; a summary cut there ends with the ``[truncated]`` marker.
    """
    stripped = text.strip()
    fitted = clip(stripped, max_chars)
    return fitted, fitted != stripped


def previous_summary_text(entry: TranscriptEntry) -> str:
    """Return the ``<summary>`` text of a stored compaction entry."""
    return compaction_summary_text(_message_text(entry))


def compaction_summary_text(content: str) -> str:
    """Return the unescaped ``<summary>`` text of a compaction message.

    Content without a ``<summary>`` element is returned unchanged.
    """
    match = _SUMMARY_ELEMENT.search(content)
    return unescape(match.group(1)) if match else content


_SECTION_HEADING = re.compile(r"^[ \t]*#{1,6}[ \t]*(.+?)[ \t]*#*[ \t]*$", re.M)


def missing_summary_sections(text: str) -> list[str]:
    """Return the ``SUMMARY_SECTIONS`` headings a model summary does not contain.

    A heading counts when a Markdown heading line names it (case and
    surrounding spaces ignored). The check is advisory: the summary is kept
    either way and the list is recorded beside it.
    """
    found = {match.group(1).strip().casefold() for match in _SECTION_HEADING.finditer(text)}
    return [section for section in SUMMARY_SECTIONS if section.casefold() not in found]


def _message_text(entry: TranscriptEntry) -> str:
    """Join the text of an entry's provider messages."""
    parts: list[str] = []
    for message in entry.messages:
        content = message.get("content")
        if isinstance(content, str):
            parts.append(content)
        elif isinstance(content, list):
            parts.extend(
                part["text"]
                for part in content
                if isinstance(part, dict) and isinstance(part.get("text"), str)
            )
    return "\n".join(part for part in parts if part.strip())


__all__ = [
    "FALLBACK_CONTENT_FILTER",
    "FALLBACK_EMPTY",
    "FALLBACK_NOTHING_TO_SUMMARIZE",
    "FALLBACK_NOT_CONFIGURED",
    "FALLBACK_OUTPUT_LIMIT",
    "FALLBACK_PROVIDER_ERROR",
    "FALLBACK_QUOTA",
    "FALLBACK_REASONS",
    "FALLBACK_REFUSAL",
    "FALLBACK_STOPPED",
    "FALLBACK_TIMEOUT",
    "FALLBACK_TOO_LONG",
    "SEARCHABLE_SUMMARY_SOURCES",
    "SUMMARY_SECTIONS",
    "SUMMARY_SOURCE_AGENT",
    "SUMMARY_SOURCE_DETERMINISTIC",
    "SUMMARY_SOURCE_MODEL",
    "compaction_summary_text",
    "fit_model_summary",
    "missing_summary_sections",
    "previous_summary_text",
]
