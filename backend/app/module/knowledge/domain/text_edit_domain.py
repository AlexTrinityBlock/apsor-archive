"""Pure rules of the agent's ``text_edit`` tool: which files, how big, what change.

``text_edit`` edits an existing file by ``file_id`` or creates a new one by
``path`` (the service resolves which file that is and refuses a path that
already holds a file). Once the current text is known, the change has exactly
four cases, decided here without I/O so they are unit-testable:

* the file does not exist and ``old_str`` is empty: create it with ``new_str``;
* the file does not exist and ``old_str`` is not empty: file not found;
* the file exists and ``old_str`` is not empty: replace the one occurrence of
  ``old_str``; zero or several occurrences are refused with addresses into the
  original text (offsets, the text around each occurrence, the exact text of
  a whitespace-insensitive match, or the nearest similar windows), never with
  a rewritten old_str to paste;
* the file exists and ``old_str`` is empty: refused, so a whole file is never
  overwritten by accident (a full rewrite passes the whole old text).

Only plain-text files on the allowlist may be written, the stored original
must decode as UTF-8 without NUL bytes, and the resulting file is capped at
``TEXT_EDIT_MAX_BYTES``. Both limits live in ``app.shared.text_edit_limits``
because the agent's tool schema states them too.
"""

import difflib
import re
from dataclasses import dataclass
from typing import Literal

from app.module.knowledge.exception.domain_error import (
    TextEditAmbiguousMatchError,
    TextEditEmptyResultError,
    TextEditFileNotFoundError,
    TextEditNoChangeError,
    TextEditNoMatchError,
    TextEditNotTextError,
    TextEditOverwriteRefusedError,
    TextEditSpan,
    TextEditTooLargeError,
    TextEditUnsupportedTypeError,
)
from app.shared.text_edit_limits import TEXT_EDIT_EXTENSIONS as SHARED_TEXT_EDIT_EXTENSIONS
from app.shared.text_edit_limits import TEXT_EDIT_MAX_BYTES

TEXT_EDIT_EXTENSIONS = frozenset(SHARED_TEXT_EDIT_EXTENSIONS)
# How many similar file paths a "file not found" error lists.
TEXT_EDIT_SIMILAR_LIMIT = 5
# Verbatim text a result or a "not found" error quotes back to the model.
TEXT_EDIT_EXCERPT_CHARS = 3_000
# Lines of context around an edit in the success snippet.
TEXT_EDIT_SNIPPET_LINES = 3
# A similar-line search stops after this many lines of a very long file.
_NEAREST_MAX_LINES = 20_000
# Characters of original text shown before and after an occurrence, and around
# a nearest candidate.
TEXT_EDIT_CONTEXT_CHARS = 80
# Occurrences (or whitespace-insensitive spans) an error lists; it also gives
# the total.
TEXT_EDIT_OCCURRENCE_LIMIT = 10
# Nearest candidate windows a no-match error lists, their longest window, and
# the least similarity a candidate needs.
TEXT_EDIT_NEAREST_LIMIT = 3
TEXT_EDIT_WINDOW_MAX_CHARS = 1_200
TEXT_EDIT_NEAREST_MIN_RATIO = 0.4
# Prefix/suffix lengths of old_str tried as anchors, longest first, and how
# many places each anchor may name.
_ANCHOR_SIZES = (48, 24, 12)
_ANCHOR_HITS = 6
# Words of old_str (at least four characters, longest first) tried as anchors,
# and the most candidate offsets collected.
_WORD = re.compile(r"\w{4,}")
_ANCHOR_WORDS = 6
_ANCHOR_MAX = 48
# Similarity is measured over at most this many characters (bounded work).
_RATIO_MAX_CHARS = 2_000

TextEditAction = Literal["created", "edited"]


@dataclass(frozen=True)
class TextEditChange:
    """The decided change: the action and the complete new file text."""

    action: TextEditAction
    content: str
    # The edited region with a few lines around it, verbatim from the new
    # content (``None`` for a created file, whose content the caller wrote).
    snippet: str | None = None

    @property
    def size_bytes(self) -> int:
        return len(self.content.encode("utf-8"))


def require_text_edit_extension(suffix: str) -> None:
    """Refuse a path whose extension is not a writable plain-text format."""
    if suffix not in TEXT_EDIT_EXTENSIONS:
        raise TextEditUnsupportedTypeError(suffix, sorted(TEXT_EDIT_EXTENSIONS))


def decode_text_original(data: bytes, *, path: str) -> str:
    """Decode a stored original for editing; binary or non-UTF-8 bytes are refused.

    The decode is strict and lossless: a leading byte-order mark stays in the
    text as U+FEFF and is written back unchanged.
    """
    if b"\x00" in data:
        raise TextEditNotTextError(path)
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise TextEditNotTextError(path) from exc


def apply_text_edit(
    current: str | None,
    old_str: str,
    new_str: str,
    *,
    path: str,
    similar: tuple[str, ...] = (),
) -> TextEditChange:
    """Decide one edit. ``current`` is ``None`` when no file exists at ``path``.

    ``similar`` names existing files with a similar path, listed in the
    not-found error so a typo is noticed. A zero or ambiguous match raises an
    error that locates the text by character offsets into ``current`` (the
    original file text), with original text only, never a rewritten old_str.
    """
    if current is None:
        if old_str:
            raise TextEditFileNotFoundError(path, similar)
        change = TextEditChange(action="created", content=new_str)
    else:
        if not old_str:
            raise TextEditOverwriteRefusedError(path)
        if old_str == new_str:
            raise TextEditNoChangeError(path)
        count = current.count(old_str)
        if count == 0:
            matches, total = whitespace_matches(current, old_str)
            if matches:
                raise TextEditNoMatchError(path, matches=matches, match_total=total)
            raise TextEditNoMatchError(path, candidates=nearest_candidates(current, old_str))
        if count > 1:
            raise TextEditAmbiguousMatchError(path, count, occurrences(current, old_str))
        start = current.index(old_str)
        content = current[:start] + new_str + current[start + len(old_str) :]
        change = TextEditChange(
            action="edited",
            content=content,
            snippet=edit_snippet(content, start, start + len(new_str)),
        )
    if not change.content.strip():
        raise TextEditEmptyResultError(path)
    if change.size_bytes > TEXT_EDIT_MAX_BYTES:
        raise TextEditTooLargeError(change.size_bytes, TEXT_EDIT_MAX_BYTES)
    return change


def _clip(value: str, limit: int = TEXT_EDIT_EXCERPT_CHARS) -> str:
    return value if len(value) <= limit else value[:limit]


def edit_snippet(content: str, start: int, end: int) -> str:
    """The lines from ``start`` to ``end`` of ``content`` plus a few around them."""
    lines = content.split("\n")
    first = content.count("\n", 0, start)
    last = content.count("\n", 0, end)
    low = max(0, first - TEXT_EDIT_SNIPPET_LINES)
    high = last + TEXT_EDIT_SNIPPET_LINES + 1
    return _clip("\n".join(lines[low:high]))


def _span_text(current: str, start: int, end: int) -> TextEditSpan:
    """A span with its exact original text, clipped to the excerpt limit."""
    text = current[start:end]
    return TextEditSpan(
        start=start,
        end=end,
        text=_clip(text),
        text_truncated=len(text) > TEXT_EDIT_EXCERPT_CHARS,
    )


def occurrences(
    current: str,
    old_str: str,
    limit: int = TEXT_EDIT_OCCURRENCE_LIMIT,
) -> tuple[TextEditSpan, ...]:
    """The first ``limit`` exact, non-overlapping occurrences of ``old_str``.

    Each carries its offsets and ``TEXT_EDIT_CONTEXT_CHARS`` characters of
    the original text before and after it, cut at the file's ends.
    """
    found: list[TextEditSpan] = []
    index = current.find(old_str)
    while index != -1 and len(found) < limit:
        end = index + len(old_str)
        found.append(
            TextEditSpan(
                start=index,
                end=end,
                before=current[max(0, index - TEXT_EDIT_CONTEXT_CHARS) : index],
                after=current[end : end + TEXT_EDIT_CONTEXT_CHARS],
            )
        )
        index = current.find(old_str, end)
    return tuple(found)


def whitespace_matches(
    current: str,
    old_str: str,
    limit: int = TEXT_EDIT_OCCURRENCE_LIMIT,
) -> tuple[tuple[TextEditSpan, ...], int]:
    """Spans that match ``old_str`` when runs of whitespace are ignored.

    The model often copies text whose spacing or line breaks differ from the
    file. Every run of whitespace in ``old_str`` (spaces, tabs, CR, LF) may
    match any run of whitespace in the file, and surrounding whitespace is
    not required. Returns the first ``limit`` spans with their exact original
    text and the total number of such spans.
    """
    words = old_str.split()
    if not words:
        return (), 0
    pattern = re.compile(r"\s+".join(re.escape(word) for word in words))
    spans: list[TextEditSpan] = []
    total = 0
    for match in pattern.finditer(current):
        total += 1
        if len(spans) < limit:
            spans.append(_span_text(current, match.start(), match.end()))
    return tuple(spans), total


def nearest_candidates(
    current: str,
    old_str: str,
    limit: int = TEXT_EDIT_NEAREST_LIMIT,
) -> tuple[TextEditSpan, ...]:
    """Up to ``limit`` windows of the original most similar to ``old_str``.

    Candidate starts come from the lines most similar to old_str's first line
    and from places where its beginning or its end occurs; each window is the
    original text from ``TEXT_EDIT_CONTEXT_CHARS`` before the candidate to as
    far after it, at most ``TEXT_EDIT_WINDOW_MAX_CHARS`` long, ranked by
    similarity. A file with one long line works too.
    """
    if not current or not old_str.strip():
        return ()
    starts = _line_candidates(current, old_str) + _anchor_candidates(current, old_str)
    width = len(old_str)
    scored: list[tuple[float, int, int, int]] = []
    seen: set[int] = set()
    for anchor in starts:
        start = max(0, anchor - TEXT_EDIT_CONTEXT_CHARS)
        end = min(
            len(current),
            anchor + width + TEXT_EDIT_CONTEXT_CHARS,
            start + TEXT_EDIT_WINDOW_MAX_CHARS,
        )
        if anchor in seen or end <= start:
            continue
        seen.add(anchor)
        compared = min(width, _RATIO_MAX_CHARS)
        body = current[anchor : anchor + compared]
        ratio = difflib.SequenceMatcher(None, body, old_str[:compared], autojunk=False).ratio()
        if ratio >= TEXT_EDIT_NEAREST_MIN_RATIO:
            scored.append((-ratio, anchor, start, end))
    scored.sort()
    chosen: list[TextEditSpan] = []
    for _ratio, _anchor, start, end in scored:
        if any(start < span.end and span.start < end for span in chosen):
            continue  # overlapping windows say the same thing twice
        chosen.append(_span_text(current, start, end))
        if len(chosen) == limit:
            break
    return tuple(sorted(chosen, key=lambda span: span.start))


def _line_candidates(current: str, old_str: str) -> list[int]:
    """Offsets of the lines most similar to the first non-blank line of old_str."""
    first = next((line.strip() for line in old_str.splitlines() if line.strip()), "")
    lines = current.splitlines(keepends=True)[:_NEAREST_MAX_LINES]
    if not first or len(lines) < 2:
        return []
    offsets: list[int] = []
    position = 0
    stripped: list[str] = []
    for line in lines:
        offsets.append(position + (len(line) - len(line.lstrip())))
        stripped.append(line.strip())
        position += len(line)
    best = difflib.get_close_matches(first, stripped, n=TEXT_EDIT_NEAREST_LIMIT * 2, cutoff=0.6)
    found: list[int] = []
    for text in best:
        found.extend(offsets[i] for i, line in enumerate(stripped) if line == text)
    return found[: TEXT_EDIT_NEAREST_LIMIT * 4]


def _anchor_candidates(current: str, old_str: str) -> list[int]:
    """Offsets where old_str would start if a piece of it is where it occurs.

    The pieces are old_str's beginning and end (longest first) and then its
    longest words; each found piece names the offset old_str would start at.
    """
    pieces: list[tuple[str, int]] = []
    for size in _ANCHOR_SIZES:
        if size < len(old_str):
            pieces.append((old_str[:size], 0))
            pieces.append((old_str[-size:], len(old_str) - size))
    words = sorted(
        {(match.group(0), match.start()) for match in _WORD.finditer(old_str)},
        key=lambda item: (-len(item[0]), item[1]),
    )
    pieces.extend(words[:_ANCHOR_WORDS])
    found: list[int] = []
    for needle, shift in pieces:
        if not needle.strip():
            continue
        index = current.find(needle)
        hits = 0
        while index != -1 and hits < _ANCHOR_HITS:
            found.append(max(0, index - shift))
            hits += 1
            index = current.find(needle, index + 1)
        if len(found) >= _ANCHOR_MAX:
            break
    return found[:_ANCHOR_MAX]
