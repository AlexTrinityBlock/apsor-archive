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

import bisect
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
# Original text a listed span shows (its beginning; the rest is omitted).
TEXT_EDIT_SPAN_CHARS = 600
# Whitespace-insensitive matches are counted up to this many ("at least").
TEXT_EDIT_MATCH_COUNT_CAP = 100
# An old_str of more tokens is not tried whitespace-insensitively.
TEXT_EDIT_FUZZY_MAX_TOKENS = 2_000
# A similar-line search compares at most this many non-blank lines, each over
# at most this many characters.
_LINE_SCAN_MAX_LINES = 2_000
_LINE_COMPARE_CHARS = 120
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
# Similarity is measured over at most this many characters, for at most this
# many candidate windows (bounded work).
_RATIO_MAX_CHARS = 300
_RATIO_MAX_WINDOWS = 24
# Words are taken from at most this much of old_str.
_ANCHOR_SCAN_CHARS = 20_000
_WORD_CHAR = re.compile(r"\w")
# Whitespace-insensitive hits inside a word skipped before the search stops.
_BOUNDARY_REJECT_MAX = 20_000
_WHITESPACE_RUN = re.compile(r"\s+")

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
            fuzzy = whitespace_matches(current, old_str)
            if fuzzy.spans:
                raise TextEditNoMatchError(
                    path,
                    matches=fuzzy.spans,
                    match_total=fuzzy.total,
                    match_total_capped=fuzzy.capped,
                )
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
    """A span with the beginning of its exact original text (``omitted_chars`` left out)."""
    length = end - start
    shown = min(length, TEXT_EDIT_SPAN_CHARS)
    return TextEditSpan(
        start=start,
        end=end,
        text=current[start : start + shown],
        text_truncated=shown < length,
        omitted_chars=length - shown,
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


@dataclass(frozen=True)
class WhitespaceMatches:
    """Whitespace-insensitive matches: the first spans, and a capped count."""

    spans: tuple[TextEditSpan, ...] = ()
    total: int = 0
    # ``total`` stopped at the cap: there are at least that many.
    capped: bool = False


def whitespace_matches(
    current: str,
    old_str: str,
    limit: int = TEXT_EDIT_OCCURRENCE_LIMIT,
) -> WhitespaceMatches:
    """Spans that match ``old_str`` when runs of whitespace are ignored.

    A locating aid only: the model often copies text whose spacing or line
    breaks differ from the file. Every run of whitespace in ``old_str``
    (spaces, tabs, CR, LF) may stand for any run in the file, surrounding
    whitespace is not required, and a span must start and end at a word
    boundary where old_str starts or ends with a word character (``dog``
    never matches inside ``hotdogs``). The work is bounded: old_str of more
    than ``TEXT_EDIT_FUZZY_MAX_TOKENS`` tokens is not tried, the search is
    ``str.find`` over a whitespace-collapsed copy of the file, at most
    ``_BOUNDARY_REJECT_MAX`` hits inside words are skipped, and counting stops
    at ``TEXT_EDIT_MATCH_COUNT_CAP``.
    """
    words = old_str.split()
    if not words or len(words) > TEXT_EDIT_FUZZY_MAX_TOKENS:
        return WhitespaceMatches()
    collapsed, run_positions, runs = _collapse(current)
    needle = " ".join(words)
    bounded_head = _WORD_CHAR.match(needle[0]) is not None
    bounded_tail = _WORD_CHAR.match(needle[-1]) is not None
    spans: list[TextEditSpan] = []
    total = 0
    rejected = 0
    index = collapsed.find(needle)
    while index != -1:
        end = index + len(needle)
        inside = (bounded_head and index > 0 and _WORD_CHAR.match(collapsed[index - 1])) or (
            bounded_tail and end < len(collapsed) and _WORD_CHAR.match(collapsed[end])
        )
        if inside:
            rejected += 1
            if rejected > _BOUNDARY_REJECT_MAX:
                break  # a locating aid: stop rather than scan forever
        else:
            if total == TEXT_EDIT_MATCH_COUNT_CAP:
                return WhitespaceMatches(tuple(spans), total, capped=True)
            total += 1
            if len(spans) < limit:
                start = _original_offset(index, run_positions, runs)
                stop = _original_offset(end - 1, run_positions, runs) + 1
                spans.append(_span_text(current, start, stop))
        index = collapsed.find(needle, index + 1)
    return WhitespaceMatches(tuple(spans), total)


def _collapse(current: str) -> tuple[str, list[int], list[tuple[int, int]]]:
    """``current`` with every whitespace run as one space, and the offset map.

    ``run_positions[k]`` is the collapsed index of run ``k``'s space and
    ``runs[k]`` its original ``(start, end)``.
    """
    pieces: list[str] = []
    run_positions: list[int] = []
    runs: list[tuple[int, int]] = []
    previous = 0
    collapsed_length = 0
    for run in _WHITESPACE_RUN.finditer(current):
        pieces.append(current[previous : run.start()])
        collapsed_length += run.start() - previous
        run_positions.append(collapsed_length)
        runs.append((run.start(), run.end()))
        pieces.append(" ")
        collapsed_length += 1
        previous = run.end()
    pieces.append(current[previous:])
    return "".join(pieces), run_positions, runs


def _original_offset(index: int, run_positions: list[int], runs: list[tuple[int, int]]) -> int:
    """The original offset of collapsed character ``index``."""
    k = bisect.bisect_right(run_positions, index) - 1
    if k < 0:
        return index
    position = run_positions[k]
    start, end = runs[k]
    if index == position:
        return start
    return end + (index - position - 1)


def nearest_candidates(
    current: str,
    old_str: str,
    limit: int = TEXT_EDIT_NEAREST_LIMIT,
) -> tuple[TextEditSpan, ...]:
    """Up to ``limit`` windows of the original most similar to ``old_str``.

    Candidate starts come from the lines most similar to old_str's first line
    and from places where its beginning, its end, or its longest words occur;
    each window is the original text from ``TEXT_EDIT_CONTEXT_CHARS`` before
    the candidate to as far after it, at most ``TEXT_EDIT_WINDOW_MAX_CHARS``
    long, ranked by similarity. A file with one long line works too. The work
    is bounded: at most ``_LINE_SCAN_MAX_LINES`` lines compared over
    ``_LINE_COMPARE_CHARS`` characters, at most ``_RATIO_MAX_WINDOWS``
    windows scored over ``_RATIO_MAX_CHARS`` characters, and a cheap
    ``quick_ratio`` filter before each full similarity.
    """
    if not current or not old_str.strip():
        return ()
    starts = _line_candidates(current, old_str) + _anchor_candidates(current, old_str)
    width = len(old_str)
    compared = min(width, _RATIO_MAX_CHARS)
    target = old_str[:compared]
    scored: list[tuple[float, int, int, int]] = []
    seen: set[int] = set()
    for anchor in starts:
        if anchor in seen:
            continue
        if len(seen) == _RATIO_MAX_WINDOWS:
            break
        seen.add(anchor)
        start = max(0, anchor - TEXT_EDIT_CONTEXT_CHARS)
        end = min(
            len(current),
            anchor + width + TEXT_EDIT_CONTEXT_CHARS,
            start + TEXT_EDIT_WINDOW_MAX_CHARS,
        )
        if end <= start:
            continue
        matcher = difflib.SequenceMatcher(
            None, current[anchor : anchor + compared], target, autojunk=False
        )
        if matcher.quick_ratio() < TEXT_EDIT_NEAREST_MIN_RATIO:
            continue
        ratio = matcher.ratio()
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
    first = first[:_LINE_COMPARE_CHARS]
    if not first:
        return []
    offsets: list[int] = []
    stripped: list[str] = []
    position = 0
    for line in current.splitlines(keepends=True):
        if len(offsets) == _LINE_SCAN_MAX_LINES:
            break
        text = line.strip()
        if text:
            offsets.append(position + (len(line) - len(line.lstrip())))
            stripped.append(text[:_LINE_COMPARE_CHARS])
        position += len(line)
    if len(stripped) < 2:
        return []
    matcher = difflib.SequenceMatcher(autojunk=False)
    matcher.set_seq2(first)
    quick: list[tuple[float, int]] = []
    for index, text in enumerate(stripped):
        matcher.set_seq1(text)
        if matcher.real_quick_ratio() < 0.6:
            continue
        score = matcher.quick_ratio()
        if score >= 0.6:
            quick.append((-score, index))
    quick.sort()
    found: list[tuple[float, int]] = []
    for _score, index in quick[: TEXT_EDIT_NEAREST_LIMIT * 4]:
        matcher.set_seq1(stripped[index])
        ratio = matcher.ratio()
        if ratio >= 0.6:
            found.append((-ratio, offsets[index]))
    found.sort()
    return [offset for _ratio, offset in found[: TEXT_EDIT_NEAREST_LIMIT * 2]]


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
    words: dict[str, int] = {}
    for match in _WORD.finditer(old_str[:_ANCHOR_SCAN_CHARS]):
        words.setdefault(match.group(0), match.start())
    longest = sorted(words.items(), key=lambda item: (-len(item[0]), item[1]))
    pieces.extend(longest[:_ANCHOR_WORDS])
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
