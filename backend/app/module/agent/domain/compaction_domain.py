"""Deterministic context estimation and compaction summaries.

Compaction never calls a provider. It estimates the active context from the
persisted entries and builds one bounded ``pi.compaction`` message. The entry's
``head_entry_id`` starts a new context segment, so the old prefix is hidden from
future requests without rewriting any immutable row.
"""

import json
import math
import re
from collections.abc import Mapping, Sequence
from decimal import Decimal
from string import Formatter
from typing import Any

from app.module.agent.domain.agent_domain import (
    ERROR_FINISH_REASONS,
    KIND_ASSISTANT,
    KIND_COMPACTION,
    KIND_COMPACTION_REQUEST,
    KIND_PAGE_CONTEXT,
    KIND_RESET,
    KIND_SYSTEM,
    KIND_TOOL_RESULT,
    KIND_USER,
    MAX_COMPACTION_LAST_USER_CHARS,
    MAX_COMPACTION_REQUESTS_CHARS,
    MAX_COMPACTION_SUMMARY_CHARS,
    EntryDraft,
    ProviderContext,
    TranscriptEntry,
)
from app.module.agent.domain.companion_persona_domain import entry_speaker
from app.module.agent.domain.context_domain import (
    active_start_entry_id,
    build_context,
)
from app.module.agent.domain.image_tokens_domain import data_url_image_tokens
from app.module.agent.domain.xml_domain import (
    TRUNCATION_MARKER,
    attributes,
    clip,
    xml_text,
)

MAX_SUMMARY_ITEM_CHARS = 280
MAX_SUMMARY_ARGUMENT_CHARS = 80
MAX_SUMMARY_ARGUMENT_VALUES = 3
MAX_SUMMARY_THINKING_CHARS = 200
MAX_COMPACTION_CARRY_CHARS = 1_200
MAX_SUMMARY_ITEMS = 40
# The latest user request is copied verbatim by code (whitespace and line breaks
# kept) into every compaction, so a long task survives any number of
# compactions. It is cut only past the runtime latest-request share of the
# compaction budget (default 10,000 characters), with an explicit
# ``[truncated]`` marker and ``truncated="true"`` on the element, whose
# ``entry_id`` names the full original in the conversation history.
LATEST_USER_REQUEST_LABEL = "Latest user request (verbatim)"
# Every earlier user request since the last reset is listed in order, one
# bounded line each, within the runtime request-log share of the compaction
# budget (default 5,000 characters). The per-request cap shrinks step by step
# until the list fits; a clipped request carries ``truncated="true"`` next to
# its ``entry_id``. Only when even the smallest cap cannot fit are middle
# requests folded into one counted ``<omitted_requests>`` element naming the
# first and last folded entry ids (the first request, which usually states the
# goal, and the newest ones always stay).
MAX_USER_REQUESTS_CHARS = MAX_COMPACTION_REQUESTS_CHARS
USER_REQUEST_ITEM_CAPS = (300, 200, 120, 60)
CHARS_PER_ESTIMATED_TOKEN = 3
# The catalog chars-per-token ratio describes English-heavy text. One CJK code
# point costs about one token even though it is one character, so charging it at
# 2.3-3.0 characters per token undercounts a Chinese or Japanese request by two
# to three times. The input estimate charges CJK characters at this tighter
# density; output-token character budgets keep the catalog ratio.
CJK_CHARS_PER_ESTIMATED_TOKEN = 1.6
_CJK_CODE_RANGES = (
    (0x1100, 0x11FF),  # Hangul Jamo
    (0x2E80, 0x2EFF),  # CJK radicals
    (0x3000, 0x303F),  # CJK symbols and punctuation
    (0x3040, 0x30FF),  # Hiragana and Katakana
    (0x3130, 0x318F),  # Hangul compatibility Jamo
    (0x31C0, 0x31EF),  # CJK strokes
    (0x3400, 0x4DBF),  # CJK Unified Ideographs Extension A
    (0x4E00, 0x9FFF),  # CJK Unified Ideographs
    (0xA960, 0xA97F),  # Hangul Jamo Extended-A
    (0xAC00, 0xD7AF),  # Hangul syllables
    (0xF900, 0xFAFF),  # CJK Compatibility Ideographs
    (0xFE30, 0xFE4F),  # CJK Compatibility Forms
    (0xFF00, 0xFFEF),  # Halfwidth and Fullwidth Forms
    (0x1B000, 0x1B16F),  # Kana Extended and Supplement
    (0x20000, 0x2FA1F),  # CJK Unified Ideographs Extension B-F
)
# Fixed XML envelope sizes. The bounded path reserves these before spending the
# remaining characters on the carry line and the summary items.
_COMPACTION_ENVELOPE_CHARS = len("<compaction><summary></summary></compaction>")
_LAST_USER_ENVELOPE_CHARS = len(
    "<last_user_input"
    f"{attributes({'label': LATEST_USER_REQUEST_LABEL, 'entry_id': 10**19, 'truncated': True})}>"
    "</last_user_input>"
)
# The operator-editable compaction template is a closed vocabulary. Literal
# braces must be doubled, and ``{max_output_tokens}`` is mandatory so the
# summary always states its bound.
_COMPACTION_TEMPLATE_FIELDS = frozenset(
    {
        "max_output_tokens",
        "max_output_chars",
        "max_items",
        "max_line_chars",
        "max_last_user_chars",
    }
)
_COMPACTION_CONTEXT_FIELDS = (
    "max_items",
    "max_line_chars",
    "max_last_user_chars",
)
_FORMATTER = Formatter()
# Pasted briefs and IME output may use full-width brackets around a token.
_CITATION_PATTERN = re.compile(
    r"[\[［](?:(?:file|memory|summary):\d+(?:#\d+)?|history:\d+|web:w[1-9]\d{0,8})[\]］]"
)
# Primary argument keys for a concrete tool line. The first key that exists
# wins, so a tool line names what the call was actually asked to do. Unknown
# tools fall back to the first scalar argument in sorted key order.
_TOOL_ARGUMENT_KEYS: dict[str, tuple[str, ...]] = {
    "web_search": ("query",),
    "search_knowledge": ("query",),
    "history_message": ("query", "id"),
    "web_fetch": ("url",),
    "read_memory": ("id", "title", "query"),
    "read_file": ("id", "title", "query"),
    "calculate": ("expression",),
    "render_plot": ("title",),
}


def active_context_entries(
    entries: Sequence[TranscriptEntry],
) -> list[TranscriptEntry]:
    """Return entries inside the newest head/reset/compaction boundary."""
    ordered = sorted(entries, key=lambda entry: entry.id)
    start = active_start_entry_id(ordered)
    if start is None:
        return []
    return [entry for entry in ordered if entry.id >= start]


def compactable_context_entries(
    entries: Sequence[TranscriptEntry],
) -> list[TranscriptEntry]:
    """Return active entries that carry conversation state, excluding system."""
    return [entry for entry in active_context_entries(entries) if entry.kind != KIND_SYSTEM]


def validate_compaction_template(template: str) -> None:
    """Reject a compaction template the renderer cannot substitute safely.

    Only the placeholders used by the default template are accepted. A literal
    brace must be doubled so a typo cannot be silently treated as text, and the
    output bound is mandatory because the summary must state its limit.
    """
    if not isinstance(template, str):
        raise ValueError("Compaction template must be a string.")
    try:
        parsed = list(_FORMATTER.parse(template))
    except ValueError as exc:
        raise ValueError("Compaction template has an unmatched brace.") from exc
    names: list[str] = []
    for _, field_name, format_spec, conversion in parsed:
        if field_name is None:
            continue
        if field_name not in _COMPACTION_TEMPLATE_FIELDS:
            raise ValueError(
                f"Compaction template has an unknown placeholder {{{field_name}}}."
            )
        if conversion or format_spec:
            raise ValueError(
                "Compaction template placeholders do not support conversions or "
                "format specifications."
            )
        names.append(field_name)
    if "max_output_tokens" not in names:
        raise ValueError(
            "Compaction template must contain the {max_output_tokens} placeholder."
        )


def render_compaction_prompt(
    template: str,
    *,
    max_output_tokens: int,
    chars_per_token: float = CHARS_PER_ESTIMATED_TOKEN,
    **context: int,
) -> str:
    """Render the deterministic compaction instruction for the next model.

    The character bound is derived from the token bound and the provider's
    characters-per-token ratio, so the instruction and the output clip always
    state the same limit. Rendering is pure: no provider, clock, or randomness.
    """
    validate_compaction_template(template)
    _validate_positive_int("max_output_tokens", max_output_tokens)
    _validate_chars_per_token(chars_per_token)
    unknown = set(context) - set(_COMPACTION_CONTEXT_FIELDS)
    if unknown:
        raise ValueError(
            "Compaction template has unknown context values: "
            f"{', '.join(sorted(unknown))}."
        )
    values = {
        "max_output_tokens": max_output_tokens,
        "max_output_chars": _char_budget(max_output_tokens, chars_per_token),
        "max_items": context.get("max_items", MAX_SUMMARY_ITEMS),
        "max_line_chars": context.get("max_line_chars", MAX_SUMMARY_ITEM_CHARS),
        "max_last_user_chars": context.get(
            "max_last_user_chars",
            MAX_COMPACTION_LAST_USER_CHARS,
        ),
    }
    for name in _COMPACTION_CONTEXT_FIELDS:
        _validate_positive_int(name, values[name])
    return template.format_map(values)


def estimate_context_tokens(
    entries: Sequence[TranscriptEntry],
    *,
    chars_per_token: float = CHARS_PER_ESTIMATED_TOKEN,
) -> int:
    """Estimate provider tokens without calling the provider.

    The estimate is intentionally conservative: a serialized character count at
    the caller's characters-per-token ratio (with a tighter CJK density),
    compared against the latest valid assistant usage. The larger value wins so
    the auto-compaction threshold cannot be bypassed by a terse usage report.
    """
    _validate_chars_per_token(chars_per_token)
    ordered = sorted(entries, key=lambda entry: entry.id)
    if not ordered:
        return 0
    char_estimate = estimate_provider_context_tokens(
        build_context(ordered),
        chars_per_token=chars_per_token,
    )

    start = active_start_entry_id(ordered)
    usage_estimate = 0
    for entry in ordered:
        if start is not None and entry.id < start:
            continue
        if entry.kind != KIND_ASSISTANT:
            continue
        data = entry.data if isinstance(entry.data, dict) else {}
        if data.get("error"):
            continue
        finish_reason = data.get("finish_reason")
        if isinstance(finish_reason, str) and finish_reason.lower() in ERROR_FINISH_REASONS:
            continue
        usage = data.get("usage")
        if not isinstance(usage, dict):
            continue
        prompt_tokens = _int_value(usage.get("prompt_tokens"))
        completion_tokens = _int_value(usage.get("completion_tokens"))
        if prompt_tokens > 0:
            usage_estimate = prompt_tokens + completion_tokens
    return max(char_estimate, usage_estimate)


def estimate_provider_context_tokens(
    context: ProviderContext,
    *,
    strip_image_data: bool = False,
    chars_per_token: float = CHARS_PER_ESTIMATED_TOKEN,
) -> int:
    """Estimate tokens for an already-built system/tools/messages request.

    ``strip_image_data`` replaces inline base64 image URLs with a short
    placeholder before serializing and charges each image its approximate
    pixel-area cost instead (``image_tokens_domain``), because providers bill an
    image by its size, not by its base64 length. Compression estimates use the
    default, so their behavior is unchanged; every estimate of an enriched
    provider request (the budget ladder and the self block, which run after
    chat-image and tool-image enrichment) opts in. ``chars_per_token`` is the primary model's
    catalog ratio, so an unknown or non-Claude model uses the conservative
    default. The serialized character count is weighted per script: ASCII keeps
    the catalog ratio, while CJK characters use the tighter density above, so a
    CJK-heavy request is never undercounted by an English ratio.
    """
    _validate_chars_per_token(chars_per_token)
    image_tokens = 0
    messages: Any = context.messages
    if strip_image_data:
        image_tokens = sum(
            data_url_image_tokens(url) for url in _image_data_urls(context.messages)
        )
        messages = _strip_image_data_urls(context.messages)
    serialized = json.dumps(
        {
            "system": context.system_message,
            "tools": context.tools,
            "messages": messages,
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    return _cjk_aware_token_estimate(serialized, chars_per_token) + image_tokens


def _is_cjk_character(character: str) -> bool:
    """Return whether one code point belongs to a CJK or fullwidth block."""
    code = ord(character)
    if code < 0x1100:
        # Latin, digits, punctuation, and the JSON envelope are the common
        # case; rejecting them before scanning the range table keeps a large
        # ASCII request cheap.
        return False
    return any(start <= code <= end for start, end in _CJK_CODE_RANGES)


def _cjk_aware_token_estimate(value: str, chars_per_token: float) -> int:
    """Estimate tokens from one serialized request using per-script density.

    The caller's ratio stays exact for non-CJK characters, so a pure-ASCII
    request produces the same estimate as before. CJK characters are charged at
    ``CJK_CHARS_PER_ESTIMATED_TOKEN`` instead, which makes a Chinese or Japanese
    conversation materially more conservative without a tokenizer, network, or
    randomness. Only the input estimate changes; output-token character budgets
    still use ``_char_budget`` and the catalog ratio.
    """
    cjk_chars = sum(1 for character in value if _is_cjk_character(character))
    if cjk_chars == 0:
        return math.ceil(len(value) / chars_per_token)
    other_chars = len(value) - cjk_chars
    weighted = other_chars / chars_per_token + (
        cjk_chars / CJK_CHARS_PER_ESTIMATED_TOKEN
    )
    return math.ceil(weighted)


IMAGE_DATA_PLACEHOLDER = "[image-data-url]"


def _image_data_urls(value: Any) -> list[str]:
    """Return every inline data URL under an ``image_url`` part, in order."""
    found: list[str] = []
    if isinstance(value, dict):
        for key, item in value.items():
            if key == "url" and isinstance(item, str) and item.startswith("data:"):
                found.append(item)
            else:
                found.extend(_image_data_urls(item))
    elif isinstance(value, list):
        for item in value:
            found.extend(_image_data_urls(item))
    return found


def _strip_image_data_urls(value: Any) -> Any:
    """Return a copy with data-URL image payloads replaced by a placeholder."""
    if isinstance(value, dict):
        return {
            key: (
                IMAGE_DATA_PLACEHOLDER
                if key == "url"
                and isinstance(item, str)
                and item.startswith("data:")
                else _strip_image_data_urls(item)
            )
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_strip_image_data_urls(item) for item in value]
    return value


def build_compaction_draft(
    entries: Sequence[TranscriptEntry],
    *,
    reason: str,
    auto: bool,
    max_summary_chars: int = MAX_COMPACTION_SUMMARY_CHARS,
    max_last_user_chars: int = MAX_COMPACTION_LAST_USER_CHARS,
    max_requests_chars: int = MAX_COMPACTION_REQUESTS_CHARS,
    target_tokens: int | None = None,
    chars_per_token: float = CHARS_PER_ESTIMATED_TOKEN,
    request_log: Sequence[TranscriptEntry] | None = None,
    model_summary: str | None = None,
    model_summary_entry_ids: Sequence[int] | None = None,
    summary_meta: Mapping[str, Any] | None = None,
    summary_attributes: Mapping[str, object] | None = None,
) -> EntryDraft:
    """Build the provider message and UI data for one compaction entry.

    The user's requests are carried mechanically, never paraphrased: every
    earlier user request since the last reset is listed first, in order, one
    bounded line each (``<user_requests>``), and the latest one is copied
    verbatim with its attachment names at the end (``<last_user_input>``).
    They come from ``request_log`` (default ``entries``), which may reach back
    past earlier compaction boundaries, so a request made before an earlier
    compaction is never lost.

    The summary, request-log, and latest-request caps come from the active
    runtime config snapshot (one compaction budget split by
    ``split_compaction_budget``); the defaults keep the pure builder usable in
    isolation. A clipped request is marked ``truncated="true"`` next to its
    ``entry_id`` so the model can read the full original from the history.

    ``target_tokens`` is the output budget used by the overflow ladder. When it
    is set, whole items are kept newest-first until the rendered entry fits the
    budget, and the summary and carry line share the derived character cap.
    Omitting it preserves the original threshold-compaction output exactly.

    ``model_summary`` replaces the deterministic summary lines with the
    caller's text (already fitted by the caller; clipped here again
    as a backstop) for a persisted compaction without ``target_tokens``.
    ``summary_meta`` (the summary source, a fallback reason, the model name) is
    merged into ``data``. The request log and the latest request stay
    mechanical either way. ``summary_attributes`` are rendered on the
    ``<summary>`` element (a display summary names its view and the ids of
    its full-summary parts).
    """
    compactable = compactable_context_entries(entries)
    requests = _user_request_entries(entries if request_log is None else request_log)
    last_user_entry = requests[-1] if requests else None
    earlier_requests = requests[:-1]
    source_entry_ids: list[int] | None = None
    if target_tokens is None:
        if model_summary is not None:
            selected = []
            source_entry_ids = list(
                model_summary_entry_ids
                if model_summary_entry_ids is not None
                else [entry.id for entry in compactable]
            )
            summary = clip(model_summary, max_summary_chars)
        else:
            selected = compactable[-MAX_SUMMARY_ITEMS:]
            omitted = len(compactable) - len(selected)
            lines: list[str] = []
            if omitted > 0:
                lines.append(f"[{omitted} earlier entries omitted]")
            lines.extend(_summary_lines(selected))
            summary = "\n".join(lines)
            if not summary:
                summary = "No active conversation content to compact."
            summary = clip(summary, max_summary_chars)
        last_user_text = (
            clip(_request_text(last_user_entry), max_last_user_chars)
            if last_user_entry is not None
            else ""
        )
        requests_block, listed = _requests_block(
            earlier_requests,
            max_requests_chars,
        )
    else:
        _validate_positive_int("target_tokens", target_tokens)
        _validate_chars_per_token(chars_per_token)
        budget_chars = _char_budget(target_tokens, chars_per_token)
        summary_cap = min(max_summary_chars, budget_chars)
        # The latest request has its own share of the budget and is not tied
        # to the summary cap.
        carry_cap = min(
            max_last_user_chars,
            max(
                0,
                budget_chars
                - _COMPACTION_ENVELOPE_CHARS
                - _LAST_USER_ENVELOPE_CHARS,
            ),
        )
        last_user_text = (
            _clip_budget(_request_text(last_user_entry), carry_cap)
            if last_user_entry is not None
            else ""
        )
        last_block = _last_user_block(
            last_user_entry,
            last_user_text,
            truncated=_was_clipped(last_user_entry, last_user_text),
        )
        # The request list may take at most half of what the carried request
        # leaves; the summary items share the rest.
        room = max(0, budget_chars - len(_compaction_content("", last_block, "")))
        requests_block, listed = _requests_block(
            earlier_requests,
            min(max_requests_chars, room // 2),
        )
        selected, summary = _bounded_summary(
            compactable,
            last_block=last_block,
            requests_block=requests_block,
            budget_chars=budget_chars,
            summary_cap=summary_cap,
        )

    last_block = _last_user_block(
        last_user_entry,
        last_user_text,
        truncated=_was_clipped(last_user_entry, last_user_text),
    )
    return EntryDraft(
        kind=KIND_COMPACTION,
        messages=[
            {
                "role": "user",
                "content": _compaction_content(
                    summary, last_block, requests_block, summary_attributes
                ),
            }
        ],
        data={
            "reason": reason,
            "summary_chars": len(summary),
            "last_user_entry_id": (last_user_entry.id if last_user_entry is not None else None),
            "user_request_entry_ids": listed,
            "user_request_count": len(earlier_requests),
            "source_entry_ids": (
                source_entry_ids
                if source_entry_ids is not None
                else [entry.id for entry in selected]
            ),
            "auto": auto,
            **(dict(summary_meta) if summary_meta else {}),
        },
    )


def _compaction_content(
    summary: str,
    last_block: str,
    requests_block: str,
    summary_attributes: Mapping[str, object] | None = None,
) -> str:
    """Render the provider-visible compaction message.

    Earlier requests come first, then the summary, and the latest request last,
    right before the conversation continues.
    """
    summary_open = (
        f"<summary{attributes(summary_attributes)}>" if summary_attributes else "<summary>"
    )
    return (
        f"<compaction>{requests_block}{summary_open}{xml_text(summary)}</summary>"
        f"{last_block}</compaction>"
    )


def _last_user_block(
    entry: TranscriptEntry | None,
    text: str,
    *,
    truncated: bool = False,
) -> str:
    """Render the labelled, verbatim latest user request.

    A clipped request adds ``truncated="true"``; its ``entry_id`` is where the
    full original can be read.
    """
    if entry is None or not text:
        return ""
    values: dict[str, object] = {"label": LATEST_USER_REQUEST_LABEL, "entry_id": entry.id}
    if truncated:
        values["truncated"] = True
    return f"<last_user_input{attributes(values)}>{xml_text(text)}</last_user_input>"


def _was_clipped(entry: TranscriptEntry | None, text: str) -> bool:
    """Return whether ``text`` is shorter than the request it was copied from."""
    return entry is not None and bool(text) and text != _request_text(entry)


def _user_request_entries(
    entries: Sequence[TranscriptEntry],
) -> list[TranscriptEntry]:
    """Return every user request since the newest reset, oldest first.

    Compaction boundaries do not stop the walk, so requests made before an
    earlier compaction stay listed; a reset (Clear) does, because the user
    asked to start over. An image-only message counts as a request. A copy a
    compaction carried past its boundary (``carried_from_entry_id``) is not a
    new request: its original is listed.
    """
    ordered = sorted(entries, key=lambda entry: entry.id)
    start = 0
    for index, entry in enumerate(ordered):
        if entry.kind == KIND_RESET:
            start = index + 1
    return [
        entry
        for entry in ordered[start:]
        if entry.kind == KIND_USER
        and not _carried_copy(entry)
        and (_user_text(entry).strip() or _attachment_names(entry))
    ]


def _carried_copy(entry: TranscriptEntry) -> bool:
    data = entry.data if isinstance(entry.data, dict) else {}
    return isinstance(data.get("carried_from_entry_id"), int)


def _attachment_names(entry: TranscriptEntry) -> list[str]:
    """Return the display names of the chat images attached to a user entry."""
    data = entry.data if isinstance(entry.data, dict) else {}
    attachments = data.get("attachments")
    if not isinstance(attachments, list):
        return []
    names: list[str] = []
    for item in attachments:
        if not isinstance(item, dict):
            continue
        name = _one_line(str(item.get("file_name") or "")) or "image"
        attachment_id = item.get("id")
        names.append(f"{name} (chat image {attachment_id})" if attachment_id else name)
    return names


def _request_text(entry: TranscriptEntry) -> str:
    """Return a user request exactly as sent, plus its attachment names."""
    text = _user_text(entry)
    names = _attachment_names(entry)
    if not names:
        return text
    attached = "Attached: " + "; ".join(names)
    return f"{text}\n\n{attached}" if text.strip() else attached


def _requests_block(
    requests: Sequence[TranscriptEntry],
    budget_chars: int,
) -> tuple[str, list[int]]:
    """Render every earlier request in order inside ``budget_chars``.

    Returns the block and the entry ids it lists. The per-request cap shrinks
    until the whole list fits; if even the smallest cap is too long, middle
    requests are folded into one counted element, keeping the first request and
    as many of the newest as fit.
    """
    if not requests or budget_chars <= 0:
        return "", []
    lines = {
        cap: [_request_line(index, entry, cap) for index, entry in enumerate(requests, 1)]
        for cap in USER_REQUEST_ITEM_CAPS
    }
    for cap in USER_REQUEST_ITEM_CAPS:
        block = _wrap_requests(len(requests), lines[cap])
        if len(block) <= budget_chars:
            return block, [entry.id for entry in requests]
    smallest = lines[USER_REQUEST_ITEM_CAPS[-1]]
    for keep_newest in range(len(requests) - 2, -1, -1):
        omitted = len(requests) - 1 - keep_newest
        folded = requests[1 : len(requests) - keep_newest]
        span = {
            "count": omitted,
            "first_entry_id": folded[0].id,
            "last_entry_id": folded[-1].id,
        }
        kept = [smallest[0], f"<omitted_requests{attributes(span)} />"]
        kept.extend(smallest[len(smallest) - keep_newest :] if keep_newest else [])
        block = _wrap_requests(len(requests), kept)
        if len(block) <= budget_chars:
            ids = [requests[0].id]
            ids.extend(entry.id for entry in requests[len(requests) - keep_newest :])
            return block, ids if keep_newest else ids[:1]
    return "", []


def _request_line(index: int, entry: TranscriptEntry, cap: int) -> str:
    """Render one earlier request on one line; a clipped one says so."""
    full = _one_line(_request_text(entry))
    text = _clip_inline(full, cap)
    values: dict[str, object] = {"n": index, "entry_id": entry.id}
    if text != full:
        values["truncated"] = True
    return f"<request{attributes(values)}>{xml_text(text)}</request>"


def _wrap_requests(count: int, lines: Sequence[str]) -> str:
    return f"<user_requests{attributes({'count': count})}>{''.join(lines)}</user_requests>"


def _bounded_summary(
    compactable: Sequence[TranscriptEntry],
    *,
    last_block: str,
    requests_block: str,
    budget_chars: int,
    summary_cap: int,
) -> tuple[list[TranscriptEntry], str]:
    """Keep the newest whole items while the rendered entry fits the budget.

    Items are dropped oldest-first, never split. If not even one item fits, the
    summary falls back to the omission notice, clipped to the remaining room.
    """
    candidates = list(compactable[-MAX_SUMMARY_ITEMS:])
    for count in range(len(candidates), -1, -1):
        selected = candidates[len(candidates) - count :] if count else []
        omitted = len(compactable) - count
        lines: list[str] = []
        if omitted > 0:
            lines.append(f"[{omitted} earlier entries omitted]")
        lines.extend(_summary_lines(selected))
        summary = "\n".join(lines)
        if count == 0:
            if not summary:
                summary = "No active conversation content to compact."
            overhead = len(_compaction_content("", last_block, requests_block))
            available = max(0, budget_chars - overhead)
            return [], _clip_budget(summary, min(summary_cap, available))
        if len(summary) > summary_cap:
            continue
        if len(_compaction_content(summary, last_block, requests_block)) <= budget_chars:
            return selected, summary
    return [], ""


def recent_turn_lines(entries: Sequence[TranscriptEntry], max_chars: int) -> str:
    """Render the newest entries as bounded summary lines within ``max_chars``.

    Used by the no-model fallback of a compaction: the most recent turns, one
    line each (the same lines as the deterministic summary), keeping whole
    lines newest-first and a counted note for the older ones left out. An
    earlier compaction is not rendered here; the caller carries its summary
    whole.
    """
    candidates = [entry for entry in entries if entry.kind != KIND_COMPACTION]
    lines = _summary_lines(candidates[-MAX_SUMMARY_ITEMS:])
    kept: list[str] = []
    used = 0
    for line in reversed(lines):
        if used + len(line) + 1 > max_chars:
            break
        kept.append(line)
        used += len(line) + 1
    kept.reverse()
    omitted = len(candidates) - len(candidates[-MAX_SUMMARY_ITEMS:]) + len(lines) - len(kept)
    if omitted > 0:
        kept.insert(0, f"[{omitted} earlier entries omitted]")
    return "\n".join(kept)


def _summary_lines(entries: Sequence[TranscriptEntry]) -> list[str]:
    """Render selected entries into compact summary lines.

    Consecutive tool-result entries with the same tool, status, and error code
    collapse into one counted line. Grouping happens here, on the selected
    window, so a run split by the window boundary is merged only inside it.
    Non-tool entries always break a run.
    """
    lines: list[str] = []
    index = 0
    while index < len(entries):
        entry = entries[index]
        data = entry.data if isinstance(entry.data, dict) else {}
        if entry.kind == KIND_TOOL_RESULT:
            end = index + 1
            if _mergeable_tool_result(data):
                key = _tool_group_key(data)
                while end < len(entries):
                    candidate = entries[end]
                    candidate_data = (
                        candidate.data if isinstance(candidate.data, dict) else {}
                    )
                    if candidate.kind != KIND_TOOL_RESULT:
                        break
                    if not _mergeable_tool_result(candidate_data):
                        break
                    if _tool_group_key(candidate_data) != key:
                        break
                    end += 1
            lines.append(_tool_line(data, entries[index:end]))
            index = end
            continue
        line = _summary_line(entry)
        if line:
            lines.append(line)
        if entry.kind == KIND_ASSISTANT:
            thinking_line = _thinking_line(data)
            if thinking_line:
                lines.append(thinking_line)
        index += 1
    return lines


def _thinking_line(data: dict[str, Any]) -> str:
    """Render one bounded reasoning trace for an assistant entry.

    This is the only place provider reasoning becomes visible to a later model.
    It is a bounded trace, not a verified fact: the summary keeps the first
    characters as an orientation hint and never the full thinking stream.
    Entries without reasoning add no line at all.
    """
    reasoning = data.get("reasoning")
    if not isinstance(reasoning, str):
        return ""
    text = _clip_inline(_one_line(reasoning), MAX_SUMMARY_THINKING_CHARS)
    return f"Thinking: {text}" if text else ""


def _mergeable_tool_result(data: dict[str, Any]) -> bool:
    """Return whether a tool result may join an identical consecutive run.

    A failed call stays individually visible and never joins a run.
    """
    if data.get("error_code"):
        return False
    return str(data.get("status") or "unknown") != "error"


def _tool_group_key(data: dict[str, Any]) -> tuple[str, str, str]:
    """Return the fields that must match for two tool results to merge."""
    return (
        str(data.get("tool") or "tool"),
        str(data.get("status") or "unknown"),
        str(data.get("error_code") or ""),
    )


def _tool_line(
    data: dict[str, Any],
    run: Sequence[TranscriptEntry],
) -> str:
    """Render one tool result, or one merged run of identical results."""
    name = str(data.get("tool") or "tool")
    status = str(data.get("status") or "unknown")
    error_code = data.get("error_code")
    label = f"Tool {name}"
    if len(run) > 1:
        label += f" ×{len(run)}"
    if error_code:
        return _clip_inline(
            f"{label}: {status} — code={error_code}",
            MAX_SUMMARY_ITEM_CHARS,
        )
    if status == "error":
        return _clip_inline(f"{label}: {status}", MAX_SUMMARY_ITEM_CHARS)
    values = _tool_argument_values(name, run)
    if not values:
        return _clip_inline(f"{label}: {status}", MAX_SUMMARY_ITEM_CHARS)
    return _clip_inline(
        f"{label}: {status} — {' | '.join(values)}",
        MAX_SUMMARY_ITEM_CHARS,
    )


def _tool_argument_values(
    name: str,
    run: Sequence[TranscriptEntry],
) -> list[str]:
    """Return distinct concrete arguments from a merged run, capped.

    Identical values are shown once; after three distinct values the line
    reports how many more were folded away.
    """
    values: list[str] = []
    seen: set[str] = set()
    for entry in run:
        data = entry.data if isinstance(entry.data, dict) else {}
        value = _tool_argument_value(name, data)
        if value is None or value in seen:
            continue
        seen.add(value)
        values.append(value)
    if len(values) > MAX_SUMMARY_ARGUMENT_VALUES:
        extra = len(values) - MAX_SUMMARY_ARGUMENT_VALUES
        return [*values[:MAX_SUMMARY_ARGUMENT_VALUES], f"+{extra} more"]
    return values


def _tool_argument_value(name: str, data: dict[str, Any]) -> str | None:
    """Pick one bounded, concrete argument value for a tool line."""
    arguments = data.get("arguments")
    if not isinstance(arguments, dict):
        return None
    if name == "present_resource":
        resource_type = _scalar_text(arguments.get("resource_type"))
        resource_id = _scalar_text(arguments.get("resource_id"))
        if resource_type and resource_id:
            return f"{resource_type}#{resource_id}"
        return resource_type or resource_id
    if name == "save_memory":
        title = _scalar_text(arguments.get("title"))
        if title:
            return _quote_argument(title)
        content = arguments.get("content")
        if isinstance(content, str):
            first_line = next(
                (line for line in content.splitlines() if line.strip()),
                "",
            )
            text = _scalar_text(first_line)
            if text:
                return _quote_argument(text)
        return None
    keys = _TOOL_ARGUMENT_KEYS.get(name)
    if keys is not None:
        for key in keys:
            value = _scalar_text(arguments.get(key))
            if value is None:
                continue
            if key == "id":
                return f"id={value}"
            return _quote_argument(value)
        return None
    for key in sorted(key for key in arguments if isinstance(key, str)):
        value = _scalar_text(arguments[key])
        if value is not None:
            return f"{key}={_quote_argument(value)}"
    return None


def _scalar_text(value: Any) -> str | None:
    """Return a bounded one-line scalar, or ``None`` for unusable values."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return str(value)
    if not isinstance(value, str):
        return None
    text = _one_line(value)
    if not text:
        return None
    return _clip_inline(text, MAX_SUMMARY_ARGUMENT_CHARS)


def _quote_argument(value: str) -> str:
    return f'"{value}"'


def _clip_inline(value: str, limit: int) -> str:
    """Clip to a hard character budget without introducing a new line."""
    if limit <= 0:
        return ""
    if len(value) <= limit:
        return value
    if limit == 1:
        return "…"
    return value[: limit - 1].rstrip() + "…"


MAX_SPEAKER_NAME_CHARS = 60


def _summary_line(entry: TranscriptEntry) -> str:
    """Render one non-tool entry, or an empty string when it has no content."""
    data = entry.data if isinstance(entry.data, dict) else {}
    if entry.kind == KIND_USER:
        return f"User: {clip(_one_line(_request_text(entry)), MAX_SUMMARY_ITEM_CHARS)}"
    if entry.kind == KIND_ASSISTANT:
        assistant_text = _assistant_text(entry)
        text = clip(
            _one_line(assistant_text),
            MAX_SUMMARY_ITEM_CHARS,
        )
        citations = ",".join(sorted(set(_CITATION_PATTERN.findall(assistant_text))))
        suffix = f" citations={citations}" if citations else ""
        # Name who said it, so a summary of a conversation with several
        # librarians keeps its attribution (compactions written from now on).
        speaker = entry_speaker(entry.data)
        name = _one_line(speaker.get("name") or "") if speaker else ""
        label = f"Assistant ({_clip_inline(name, MAX_SPEAKER_NAME_CHARS)})" if name else "Assistant"
        return f"{label}: {text}{suffix}" if text else ""
    if entry.kind == KIND_PAGE_CONTEXT:
        key = data.get("page_key")
        path = data.get("path")
        return f"Page context: {key or path or 'unknown'}"
    if entry.kind == KIND_RESET:
        return f"Boundary: context cleared ({data.get('reason') or 'reset'})."
    if entry.kind == KIND_COMPACTION_REQUEST:
        # The system's request for a handoff note is not conversation content.
        return ""
    if entry.kind == KIND_COMPACTION:
        previous = _previous_summary(_role_text(entry, "user"))
        if previous:
            return "Previous compaction: " + clip(
                _one_line(previous),
                MAX_COMPACTION_CARRY_CHARS,
            )
        return f"Boundary: context compacted ({data.get('reason') or 'compaction'})."
    return f"Entry {entry.kind}."


def _previous_summary(content: str) -> str:
    """Return the summary text of an earlier compaction message.

    The earlier requests and the latest request are listed again from the log,
    so only the summary part is carried forward; content without a summary
    element is returned unchanged.
    """
    start = content.find("<summary")
    opened = content.find(">", start) + 1 if start >= 0 else 0
    end = content.rfind("</summary>")
    if start < 0 or opened <= 0 or end < opened:
        return content
    inner = content[opened:end]
    return inner.replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")


def _user_text(entry: TranscriptEntry | None) -> str:
    if entry is None:
        return ""
    return _role_text(entry, "user")


def _assistant_text(entry: TranscriptEntry) -> str:
    return _role_text(entry, "assistant")


def _role_text(entry: TranscriptEntry, role: str) -> str:
    for message in reversed(entry.messages):
        if message.get("role") != role:
            continue
        content = message.get("content")
        if isinstance(content, str) and content.strip():
            return content
    return ""


def _one_line(value: str) -> str:
    return " ".join(value.split())


def _validate_positive_int(name: str, value: int) -> None:
    if not isinstance(value, int) or isinstance(value, bool) or value < 1:
        raise ValueError(f"{name} must be a positive integer.")


def _validate_chars_per_token(chars_per_token: float) -> None:
    if not isinstance(chars_per_token, (int, float)) or isinstance(chars_per_token, bool):
        raise ValueError("chars_per_token must be a number.")
    if not math.isfinite(chars_per_token) or chars_per_token <= 0:
        raise ValueError("chars_per_token must be a positive finite number.")


def _char_budget(tokens: int, chars_per_token: float) -> int:
    """Return the integer character allowance for a token budget.

    ``Decimal(str(...))`` keeps catalog ratios such as 2.3 exact, so the default
    2,600-token cap reads 5,980 characters instead of a binary-float 5,979.
    """
    ratio = Decimal(str(chars_per_token))
    return max(1, math.floor(Decimal(tokens) * ratio))


def _clip_budget(value: str, limit: int) -> str:
    """Clip to a hard character budget, even below the truncation marker."""
    if limit <= 0:
        return ""
    if len(value) <= limit:
        return value
    if limit <= len(TRUNCATION_MARKER):
        return ""
    return clip(value, limit)


def _int_value(value: Any) -> int:
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    return 0


__all__ = [
    "active_context_entries",
    "build_compaction_draft",
    "compactable_context_entries",
    "estimate_context_tokens",
    "estimate_provider_context_tokens",
    "recent_turn_lines",
    "render_compaction_prompt",
    "validate_compaction_template",
]
