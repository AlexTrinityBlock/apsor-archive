"""Display summary and full-summary parts of a model-written compaction.

The agent's handoff note (or, on older entries, the auxiliary model's
summary) has the six ``SUMMARY_SECTIONS``. Its length target is soft. When
the answer fits the display-summary target, the compaction shows it unchanged
and it is the whole summary. When it is longer:

- the **full summary** is kept whole, split into parts on heading and bullet
  boundaries (never inside a ``[label]`` citation), and each part is stored as
  its own ``pi.full-summary`` history entry whose text starts with a header
  naming the compaction, its position (part k of N), and the previous and
  next part ids;
- the **display summary** the model sees in context is never cut from the
  tail: Goal and completion criteria, Decisions and constraints, Open
  questions, and Next steps stay whole (clipped proportionally, every heading
  kept, only when they alone exceed the target), and Progress and results and
  Dead ends keep whole bullets from the start, followed by a counted pointer
  to the full-summary part that holds the rest.

A summary without the six headings falls back to the head and the tail of the
text with one counted pointer in the middle. Everything here is pure; the ids
come from the repository, which reserves them before rendering.
"""

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from app.module.agent.domain.agent_domain import (
    KIND_COMPACTION,
    KIND_FULL_SUMMARY,
    EntryDraft,
    TranscriptEntry,
)
from app.module.agent.domain.compaction_domain import build_compaction_draft
from app.module.agent.domain.compaction_summary_domain import SUMMARY_SECTIONS

# ``data.summary_view`` of a model-written compaction and of a full-summary part.
DISPLAY_SUMMARY_VIEW = "display_summary"
FULL_SUMMARY_VIEW = "full_summary"
PROGRESS_SECTION = "Progress and results"
DEAD_ENDS_SECTION = "Dead ends"
# Sections the display summary always keeps whole when they fit.
PROTECTED_SECTIONS = tuple(
    name for name in SUMMARY_SECTIONS if name not in {PROGRESS_SECTION, DEAD_ENDS_SECTION}
)
# Room kept for a part's header inside the part size.
PART_HEADER_RESERVE_CHARS = 320

_HEADING_LINE = re.compile(r"^[ \t]*#{1,6}[ \t]*(.+?)[ \t]*#*[ \t]*$")
_BULLET_LINE = re.compile(r"^(?:[-*+]|\d{1,3}[.)])[ \t]")
_SECTION_NAMES = {name.casefold(): name for name in SUMMARY_SECTIONS}


@dataclass(frozen=True)
class _Section:
    name: str
    heading: str
    items: list[str]

    def render(self, items: Sequence[str] | None = None) -> str:
        body = "\n".join(self.items if items is None else items)
        return f"{self.heading}\n{body}" if body else self.heading


def build_model_compaction_draft(
    transcript: Sequence[TranscriptEntry],
    *,
    reason: str,
    auto: bool,
    full_summary: str,
    display_chars: int,
    part_chars: int,
    max_last_user_chars: int,
    max_requests_chars: int,
    source_entry_ids: Sequence[int],
    summary_meta: Mapping[str, Any],
    prev_summary_id: int | None,
) -> EntryDraft:
    """Return the compaction draft for a model-written summary.

    The draft reserves its ids: one for the compaction itself and, when the
    summary is longer than ``display_chars``, one per full-summary part. The
    parts are inserted first (lower ids, so they sit before the boundary and
    never join an active context) and every part and the display summary name
    the real ids. A summary within the target is shown unchanged and is its
    own full summary (``complete="true"``, nothing else is written).
    """
    full = full_summary.strip()
    condensed = len(full) > display_chars
    bodies = full_summary_part_bodies(full, part_chars) if condensed else []
    base_meta: dict[str, Any] = {
        **summary_meta,
        "summary_view": DISPLAY_SUMMARY_VIEW,
        "display_summary_target_chars": display_chars,
        "full_summary_chars": len(full),
        "display_summary_condensed": condensed,
        "prev_summary_id": prev_summary_id,
    }

    def boundary(
        summary: str, attributes: Mapping[str, object], meta: dict[str, Any]
    ) -> EntryDraft:
        return build_compaction_draft(
            transcript,
            reason=reason,
            auto=auto,
            max_summary_chars=max(1, len(summary)),
            max_last_user_chars=max_last_user_chars,
            max_requests_chars=max_requests_chars,
            model_summary=summary,
            model_summary_entry_ids=source_entry_ids,
            summary_meta=meta,
            summary_attributes=attributes,
        )

    def finalize(ids: Sequence[int]) -> list[EntryDraft]:
        compaction_id = ids[-1]
        if not condensed:
            return [
                boundary(
                    full,
                    {"view": DISPLAY_SUMMARY_VIEW, "complete": True},
                    {**base_meta, "display_summary_chars": len(full), "full_summary_part_ids": []},
                )
            ]
        part_ids = list(ids[:-1])
        display = display_summary(full, display_chars, part_ids=part_ids, part_bodies=bodies)
        parts = [
            EntryDraft(
                kind=KIND_FULL_SUMMARY,
                messages=[],
                data={
                    "summary_view": FULL_SUMMARY_VIEW,
                    "compaction_entry_id": compaction_id,
                    "part": number,
                    "parts": len(part_ids),
                    "part_ids": part_ids,
                    "part_header": full_summary_part_header(
                        compaction_id=compaction_id,
                        part=number,
                        parts=len(part_ids),
                        part_ids=part_ids,
                    ),
                    "full_summary": body,
                    "full_summary_chars": len(full),
                    "source_entry_ids": list(source_entry_ids),
                    "summary_source": summary_meta.get("summary_source"),
                    "summary_model": summary_meta.get("summary_model"),
                    "summary_prompt_version": summary_meta.get("summary_prompt_version"),
                },
            )
            for number, body in enumerate(bodies, start=1)
        ]
        shown = boundary(
            display,
            {
                "view": DISPLAY_SUMMARY_VIEW,
                "complete": False,
                "full_summary_ids": " ".join(str(value) for value in part_ids),
            },
            {**base_meta, "display_summary_chars": len(display), "full_summary_part_ids": part_ids},
        )
        return [*parts, shown]

    return EntryDraft(
        kind=KIND_COMPACTION,
        messages=[],
        data=None,
        reserve_ids=len(bodies) + 1,
        finalize=finalize,
    )


def full_summary_part_text(data: object) -> str:
    """Return the history text of one stored full-summary part (header + body)."""
    if not isinstance(data, Mapping):
        return ""
    header = data.get("part_header")
    body = data.get("full_summary")
    if not isinstance(body, str):
        return ""
    return f"{header}\n{body}" if isinstance(header, str) and header else body


def full_summary_part_bodies(text: str, part_chars: int) -> list[str]:
    """Split a full summary into part bodies of at most ``part_chars``.

    The cut points are heading and bullet boundaries; a heading stays with the
    item after it, and a single item longer than a part is split at a line
    break, else at a space outside any ``[...]`` citation. The header each
    part gets is reserved inside ``part_chars``.
    """
    limit = max(200, part_chars - PART_HEADER_RESERVE_CHARS)
    units: list[str] = []
    for unit in _units(text.strip()):
        units.extend(_split_long(unit, limit))
    parts: list[str] = []
    current: list[str] = []
    size = 0
    for unit in units:
        extra = len(unit) + (1 if current else 0)
        if current and size + extra > limit:
            parts.append("\n".join(current))
            current, size = [], 0
            extra = len(unit)
        current.append(unit)
        size += extra
    if current:
        parts.append("\n".join(current))
    return parts or [""]


def full_summary_part_header(
    *, compaction_id: int, part: int, parts: int, part_ids: Sequence[int]
) -> str:
    """Return the line that starts one stored full-summary part."""
    words = [
        f"[Full summary of compaction [history:{compaction_id}], part {part} of {parts}"
    ]
    if part > 1:
        words.append(f"previous part [history:{part_ids[part - 2]}]")
    if part < parts:
        words.append(f"next part [history:{part_ids[part]}]")
    others = ", ".join(f"[history:{value}]" for value in part_ids)
    return (
        "; ".join(words)
        + f". All parts: {others}; read one with history_message message_id=<id>.]"
    )


def display_summary(
    full: str,
    target_chars: int,
    *,
    part_ids: Sequence[int],
    part_bodies: Sequence[str],
) -> str:
    """Return the display summary of a full summary longer than the target."""
    text = full.strip()
    refs = ", ".join(f"[history:{value}]" for value in part_ids)
    note = (
        f"[Display summary, shortened to about {target_chars} characters. The full "
        f"summary ({len(text)} characters) is in the conversation history in "
        f"{len(part_ids)} part{'s' if len(part_ids) != 1 else ''}: {refs}.]"
    )
    parsed = _parse(text)
    if parsed is None:
        return _head_and_tail(text, target_chars, note, part_ids, part_bodies)
    preamble, sections = parsed

    def pointer(noun: str, count: int, first_dropped: str) -> str:
        part_id = _part_holding(first_dropped, part_ids, part_bodies)
        return (
            f"[{count} more {noun}: open history_message message_id={part_id} to "
            "read them in the full summary]"
        )

    def results_pointer(count: int, first: str) -> str:
        noun = "result and its sources" if count == 1 else "results and their sources"
        return pointer(noun, count, first)

    def dead_ends_pointer(count: int, first: str) -> str:
        return pointer("dead end" if count == 1 else "dead ends", count, first)

    by_name = {section.name: section for section in sections}
    progress = by_name[PROGRESS_SECTION]
    dead_ends = by_name[DEAD_ENDS_SECTION]
    protected = [section for section in sections if section.name in PROTECTED_SECTIONS]
    head = [note, preamble] if preamble else [note]
    separators = len(head) + len(sections) - 1
    fixed = (
        sum(len(part) for part in head)
        + sum(len(section.render()) for section in protected)
        + len(progress.heading)
        + len(dead_ends.heading)
        + 2
        + separators
    )
    room = target_chars - fixed
    minimum = 2 * len(results_pointer(999, ""))
    clipped: dict[str, list[str]] = {}
    if room < minimum:
        # Even the protected sections exceed the target: share what is left
        # among them, keep every heading and every section within its fair
        # share whole, clip only the longer ones (with a pointer each), and
        # show no results or dead ends beyond their pointers.
        protected_bodies = sum(len("\n".join(section.items)) for section in protected)
        shares = _fair_shares(
            {section.name: len("\n".join(section.items)) for section in protected},
            max(0, protected_bodies - (minimum - room)),
        )
        for section in protected:
            body = "\n".join(section.items)
            share = shares[section.name]
            if len(body) <= share:
                continue
            kept = _cut(body, max(0, share - 120))
            part_id = _part_holding(body[len(kept) :], part_ids, part_bodies)
            marker = (
                f"[section shortened: open history_message message_id={part_id} to "
                "read the rest in the full summary]"
            )
            clipped[section.name] = [kept, marker] if kept else [marker]
        progress_items = _fit_items(progress.items, 0, results_pointer)
        dead_end_items = _fit_items(dead_ends.items, 0, dead_ends_pointer)
    else:
        dead_body = len("\n".join(dead_ends.items))
        dead_room = dead_body if dead_body <= room // 2 else room // 2
        dead_end_items = _fit_items(dead_ends.items, dead_room, dead_ends_pointer)
        progress_room = room - len("\n".join(dead_end_items))
        progress_items = _fit_items(progress.items, progress_room, results_pointer)
    rendered: list[str] = list(head)
    for section in sections:
        if section.name == PROGRESS_SECTION:
            rendered.append(section.render(progress_items))
        elif section.name == DEAD_ENDS_SECTION:
            rendered.append(section.render(dead_end_items))
        else:
            rendered.append(section.render(clipped.get(section.name)))
    return "\n".join(rendered)


def _fair_shares(lengths: Mapping[str, int], total: int) -> dict[str, int]:
    """Split ``total`` so a length within its equal share keeps all of it."""
    shares: dict[str, int] = {}
    remaining = dict(lengths)
    budget = total
    while remaining:
        equal = budget // len(remaining)
        small = {name: length for name, length in remaining.items() if length <= equal}
        if not small:
            shares.update({name: equal for name in remaining})
            break
        for name, length in small.items():
            shares[name] = length
            budget -= length
            del remaining[name]
    return shares


def _fit_items(
    items: Sequence[str], room: int, pointer: Callable[[int, str], str]
) -> list[str]:
    """Keep whole items from the start, then a pointer for the dropped ones."""
    if len("\n".join(items)) <= room:
        return list(items)
    for keep in range(len(items) - 1, -1, -1):
        dropped = len(items) - keep
        kept = [*items[:keep], pointer(dropped, items[keep])]
        if len("\n".join(kept)) <= room or keep == 0:
            return kept
    return [pointer(len(items), items[0] if items else "")]


def _head_and_tail(
    text: str,
    target_chars: int,
    note: str,
    part_ids: Sequence[int],
    part_bodies: Sequence[str],
) -> str:
    """Keep the start and the end of a summary that lacks the headings."""
    room = max(0, target_chars - len(note) - 160)
    head = _cut(text, room * 2 // 3)
    tail_room = room - len(head)
    tail = text[len(text) - tail_room :] if tail_room > 0 else ""
    if "\n" in tail:
        tail = tail[tail.index("\n") + 1 :]
    omitted = text[len(head) : len(text) - len(tail)]
    part_id = _part_holding(omitted.strip(), part_ids, part_bodies)
    marker = (
        f"[{len(omitted)} characters omitted: open history_message "
        f"message_id={part_id} to read them in the full summary]"
    )
    return "\n".join(value for value in (note, head, marker, tail) if value)


def _part_holding(
    fragment: str, part_ids: Sequence[int], part_bodies: Sequence[str]
) -> int:
    """Return the id of the part that holds the start of ``fragment``."""
    probe = fragment.strip()[:80]
    if probe:
        for part_id, body in zip(part_ids, part_bodies, strict=False):
            if probe in body:
                return part_id
    return part_ids[0]


def _cut(text: str, limit: int) -> str:
    """Return the start of ``text`` up to ``limit``, ending at a line or space."""
    if len(text) <= limit:
        return text
    window = text[:limit]
    for separator in ("\n", " "):
        at = _safe_break(window, separator)
        if at > limit // 2:
            return window[:at].rstrip()
    return window.rstrip()


def _safe_break(window: str, separator: str) -> int:
    """Return the last ``separator`` index of ``window`` outside a ``[...]``."""
    depth = 0
    best = -1
    for index, char in enumerate(window):
        if char == "[":
            depth += 1
        elif char == "]" and depth:
            depth -= 1
        elif char == separator and depth == 0:
            best = index
    return best


def _parse(text: str) -> tuple[str, list[_Section]] | None:
    """Split a summary into its six sections, or ``None`` if one is missing."""
    lines = text.split("\n")
    starts: list[tuple[int, str]] = []
    seen: set[str] = set()
    for index, line in enumerate(lines):
        match = _HEADING_LINE.match(line)
        if match is None:
            continue
        name = _SECTION_NAMES.get(match.group(1).strip().casefold())
        if name is None or name in seen:
            continue
        seen.add(name)
        starts.append((index, name))
    if [name for _, name in starts] != list(SUMMARY_SECTIONS):
        return None
    preamble = "\n".join(lines[: starts[0][0]]).strip()
    sections: list[_Section] = []
    for position, (index, name) in enumerate(starts):
        end = starts[position + 1][0] if position + 1 < len(starts) else len(lines)
        body = "\n".join(lines[index + 1 : end]).strip("\n")
        sections.append(_Section(name=name, heading=lines[index].strip(), items=_items(body)))
    return preamble, sections


def _items(body: str) -> list[str]:
    """Split a section body into whole items: a bullet with its continuation."""
    items: list[list[str]] = []
    for line in body.split("\n"):
        if not items or _BULLET_LINE.match(line):
            items.append([line])
        else:
            items[-1].append(line)
    rendered = ["\n".join(item).rstrip() for item in items]
    return [item for item in rendered if item.strip()]


def _units(text: str) -> list[str]:
    """Split any summary into heading and bullet units; a heading joins the next."""
    units: list[list[str]] = []
    glue = False
    for line in text.split("\n"):
        heading = _HEADING_LINE.match(line) is not None
        starts = heading or _BULLET_LINE.match(line) is not None
        if not units or (starts and not glue):
            units.append([line])
        else:
            units[-1].append(line)
        glue = heading
    return [rendered for rendered in ("\n".join(unit).strip("\n") for unit in units) if rendered]


def _split_long(unit: str, limit: int) -> list[str]:
    """Split one unit longer than ``limit`` at lines, else at safe spaces."""
    pieces: list[str] = []
    rest = unit
    while len(rest) > limit:
        window = rest[:limit]
        at = window.rfind("\n")
        if at <= limit // 2:
            at = _safe_break(window, " ")
        if at <= 0:
            at = limit
        pieces.append(rest[:at].rstrip())
        rest = rest[at:].lstrip()
    if rest:
        pieces.append(rest)
    return pieces


__all__ = [
    "DEAD_ENDS_SECTION",
    "DISPLAY_SUMMARY_VIEW",
    "FULL_SUMMARY_VIEW",
    "PART_HEADER_RESERVE_CHARS",
    "PROGRESS_SECTION",
    "PROTECTED_SECTIONS",
    "build_model_compaction_draft",
    "display_summary",
    "full_summary_part_bodies",
    "full_summary_part_header",
    "full_summary_part_text",
]
