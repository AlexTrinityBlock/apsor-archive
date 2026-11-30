"""Pure rules for contextual retrieval of file chunks.

Contextual retrieval prepends a short, model-written context to each file
chunk before it is embedded and keyword-indexed, so a chunk that says "the
committee approved it on Tuesday" is also found by the document, section,
and entities it refers to. The chunk text itself is never changed: display,
citations, ``read_file``, and grep keep reading ``chunk.content``.

Only ``source_kind='file'`` chunks are contextualized. Memories, summaries,
conversation history, and companion content keep their plain embedding input.

The prompt is deliberately stable. The system prompt is a constant and the
user message starts with the document-level part (path), so providers with
automatic prefix caching reuse the shared prefix across a file's chunks.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass

# Owner rule: a generated context is at most 100 output tokens. The request
# cap enforces it; the prompt asks for 1-3 sentences so the model rarely hits
# the cap mid-sentence.
CONTEXT_MAX_OUTPUT_TOKENS = 100
# Neighbours on each side of the target chunk.
CONTEXT_NEIGHBOUR_RADIUS = 2
# A chunk is bounded by the chunker's target size; this cap only protects the
# prompt from an unusually large neighbour after a settings change.
CONTEXT_NEIGHBOUR_MAX_CHARS = 6_000
# A defensive ceiling on what is stored, far above 100 tokens in any script.
CONTEXT_MAX_STORED_CHARS = 800
# Separator between the context and the chunk text in the embedding and
# lexical representation.
CONTEXT_SEPARATOR = "\n\n"

CONTEXT_SYSTEM_PROMPT = (
    "You write retrieval context for one chunk of a document in a private "
    "archive. The context is prepended to the chunk before it is indexed for "
    "search, so it must help a search engine find the chunk.\n"
    "\n"
    "Rules:\n"
    "- Situate the chunk within the document: name the document, the section "
    "or topic it belongs to, and what it refers to.\n"
    "- Resolve pronouns and vague references (it, they, this project, the "
    "meeting) to the concrete people, organizations, places, products, and "
    "dates they mean, using the surrounding text.\n"
    "- Do not restate or summarize the chunk itself, and do not add facts "
    "that are not supported by the text.\n"
    "- Write in the same language as the document text.\n"
    "- Be at most 100 tokens: one to three short, complete sentences.\n"
    "- Output only the context sentences, with no preamble, labels, quotes, "
    "or markdown."
)

SINGLE_CHUNK_SYSTEM_PROMPT = (
    "You write retrieval context for a short document in a private archive. "
    "The whole document is one chunk; the context is prepended to it before "
    "it is indexed for search, so it must help a search engine find it.\n"
    "\n"
    "Rules:\n"
    "- Summarize what the document is: its kind, subject, the main people, "
    "organizations, places, products, and dates it concerns.\n"
    "- Resolve vague references to the concrete names they mean when the "
    "text allows it.\n"
    "- Do not add facts that are not supported by the text.\n"
    "- Write in the same language as the document text.\n"
    "- Be at most 100 tokens: one to three short, complete sentences.\n"
    "- Output only the context sentences, with no preamble, labels, quotes, "
    "or markdown."
)

# Terminal punctuation for Latin and CJK scripts, optionally followed by a
# closing quote or bracket.
_SENTENCE_END = re.compile(r"[.!?。！？…][\"'”’」』)）\]]*")
_WRAPPING_QUOTES = frozenset({'"', "'", "“", "”", "「", "」"})
_LABEL_PREFIX = re.compile(r"^(?:context|retrieval context)\s*[:：]\s*", re.IGNORECASE)


@dataclass(frozen=True)
class ContextWindow:
    """The neighbours shown to the model for one target chunk."""

    before: tuple[str, ...]
    chunk: str
    after: tuple[str, ...]

    @property
    def single(self) -> bool:
        """True when the file has exactly one chunk (document-summary path)."""
        return not self.before and not self.after


def context_window(
    contents: Sequence[str],
    position: int,
    *,
    radius: int = CONTEXT_NEIGHBOUR_RADIUS,
) -> ContextWindow:
    """Return up to ``radius`` chunks before and after ``contents[position]``.

    ``position`` is a zero-based index into the file's chunks in order. The
    first chunk has no ``before``, the last has no ``after``, and a file with
    one chunk has neither.
    """
    if position < 0 or position >= len(contents):
        raise IndexError(position)
    span = max(0, radius)
    before = tuple(contents[max(0, position - span) : position])
    after = tuple(contents[position + 1 : position + 1 + span])
    return ContextWindow(before=before, chunk=contents[position], after=after)


def _clip(text: str, limit: int = CONTEXT_NEIGHBOUR_MAX_CHARS) -> str:
    stripped = text.strip()
    if len(stripped) <= limit:
        return stripped
    return stripped[:limit].rstrip() + " ..."


def build_context_prompt(document_path: str, window: ContextWindow) -> tuple[str, str]:
    """Return ``(system_prompt, user_prompt)`` for one chunk.

    The user prompt opens with the document-level part so the shared prefix
    across one file's calls is as long as possible; the variable window and
    the target chunk come last.
    """
    if window.single:
        user = (
            f"<document path=\"{document_path}\">\n"
            f"{_clip(window.chunk)}\n"
            "</document>\n"
            "\n"
            "Write the retrieval context for this document."
        )
        return SINGLE_CHUNK_SYSTEM_PROMPT, user
    parts = [f"<document path=\"{document_path}\">"]
    if window.before:
        parts.append("<preceding_chunks>")
        parts.extend(_clip(text) for text in window.before)
        parts.append("</preceding_chunks>")
    parts.append("<chunk>")
    parts.append(_clip(window.chunk))
    parts.append("</chunk>")
    if window.after:
        parts.append("<following_chunks>")
        parts.extend(_clip(text) for text in window.after)
        parts.append("</following_chunks>")
    parts.append("</document>")
    parts.append("")
    parts.append(
        "Write the retrieval context that situates the text inside <chunk> "
        "within this document."
    )
    return CONTEXT_SYSTEM_PROMPT, "\n".join(parts)


def clean_context(raw: str) -> str | None:
    """Normalize one model answer into a stored context, or ``None``.

    Removes a leading "Context:" label and wrapping quotes, collapses
    whitespace, and trims a reply that was cut off by the 100-token cap back
    to its last complete sentence when one exists. An empty answer is
    ``None`` so the caller falls back to the plain chunk.
    """
    text = " ".join(raw.split())
    text = _LABEL_PREFIX.sub("", text).strip()
    if text[:1] in _WRAPPING_QUOTES:
        # A wrapped answer (possibly cut before its closing quote).
        text = text.strip("".join(_WRAPPING_QUOTES)).strip()
    if not text:
        return None
    text = trim_to_sentence(text)
    if len(text) > CONTEXT_MAX_STORED_CHARS:
        text = trim_to_sentence(text[:CONTEXT_MAX_STORED_CHARS].rstrip())
    return text or None


def trim_to_sentence(text: str) -> str:
    """Cut a truncated reply back to its last complete sentence.

    A reply that already ends on terminal punctuation is returned unchanged.
    When no sentence boundary exists at all, the text is kept as is: a
    fragment still carries useful entities for retrieval.
    """
    stripped = text.strip()
    if not stripped:
        return stripped
    last_end = None
    for match in _SENTENCE_END.finditer(stripped):
        last_end = match.end()
    if last_end is None or last_end == len(stripped):
        return stripped
    return stripped[:last_end].strip()


def compose_contextual_text(context: str | None, content: str) -> str:
    """Return the embedding and keyword-index input for one chunk.

    With a context this is ``context + "\\n\\n" + content``; without one it is
    the plain content, byte for byte, so non-file chunks and chunks whose
    context generation failed keep their previous representation.
    """
    if context is None or not context.strip():
        return content
    return f"{context.strip()}{CONTEXT_SEPARATOR}{content}"


__all__ = [
    "CONTEXT_MAX_OUTPUT_TOKENS",
    "CONTEXT_NEIGHBOUR_RADIUS",
    "CONTEXT_SYSTEM_PROMPT",
    "SINGLE_CHUNK_SYSTEM_PROMPT",
    "ContextWindow",
    "build_context_prompt",
    "clean_context",
    "compose_contextual_text",
    "context_window",
    "trim_to_sentence",
]
