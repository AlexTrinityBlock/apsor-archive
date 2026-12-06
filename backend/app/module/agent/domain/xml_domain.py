"""Small XML helpers for provider-facing context blocks.

Tool results, status blocks, and other context wrappers are data, not
instructions. Every block the model reads is strict, well-formed XML: every
dynamic value is escaped before it enters an element or attribute, long values
are clipped before escaping so an entity is never cut in half, and a clipped
value is marked with an explicit ``<truncated .../>`` element instead of a
bracket-style text marker.
"""

import re
from collections.abc import Mapping
from xml.sax.saxutils import escape  # nosec B406 # escapes output only, parses nothing

# Plain-text marker for values that never enter model-facing XML (UI excerpts
# and the deterministic compaction summary text).
TRUNCATION_MARKER = "\n[truncated]"
TRUNCATED_ELEMENT = "truncated"


# Characters outside the XML 1.0 ``Char`` production (XML 1.0 Fifth Edition,
# section 2.2, https://www.w3.org/TR/xml/#charsets):
#   Char ::= #x9 | #xA | #xD | [#x20-#xD7FF] | [#xE000-#xFFFD] | [#x10000-#x10FFFF]
# Escaping cannot make them legal (a character reference to one is not
# well-formed either), so each becomes U+FFFD REPLACEMENT CHARACTER: C0
# controls other than tab, line feed, and carriage return, lone surrogates,
# U+FFFE, and U+FFFF. Legal text is never touched.
_XML_ILLEGAL_CHARS = re.compile("[^\t\n\r\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]")
XML_REPLACEMENT_CHAR = "\ufffd"
# ``saxutils.escape`` always escapes ``&``, ``<``, and ``>``; an attribute value
# also escapes both quote characters so it is safe inside double quotes.
_ATTR_ENTITIES = {'"': "&quot;", "'": "&apos;"}


def xml_chars(value: str) -> str:
    """Replace every character XML 1.0 forbids with U+FFFD."""
    return _XML_ILLEGAL_CHARS.sub(XML_REPLACEMENT_CHAR, value)


def xml_text(value: object) -> str:
    """Escape a value for XML element text (``xml.sax.saxutils.escape``)."""
    return escape(xml_chars(str(value)))


def xml_attr(value: object) -> str:
    """Return a double-quoted XML attribute value; booleans render as ``true``/``false``.

    ``saxutils.quoteattr`` is not used because it picks single quotes for a
    value with ``"`` and writes newlines as character references, which would
    change the bytes of attributes the model has already seen.
    """
    if isinstance(value, bool):
        return '"true"' if value else '"false"'
    return '"' + escape(xml_chars(str(value)), _ATTR_ENTITIES) + '"'


def clip(value: str, limit: int) -> str:
    """Bound a string and make truncation explicit."""
    if limit <= 0:
        return ""
    if len(value) <= limit:
        return value
    keep = max(0, limit - len(TRUNCATION_MARKER))
    return value[:keep].rstrip() + TRUNCATION_MARKER


def attributes(
    values: Mapping[str, object],
    *,
    sort_keys: bool = False,
) -> str:
    """Render an attribute string for an element.

    ``sort_keys`` makes the output independent of mapping order, which the
    provider-only agent status block requires. Frozen prompt and tool payloads
    keep insertion order so their bytes stay stable.
    """
    items = sorted(values.items()) if sort_keys else values.items()
    return "".join(f" {key}={xml_attr(value)}" for key, value in items)


def truncated_element(
    *,
    limit_chars: int,
    original_chars: int,
    reason: str | None = None,
) -> str:
    """Return the explicit marker for content cut at ``limit_chars``.

    ``reason`` names the limit that cut it, using the same name the model sees
    elsewhere (for example ``tool_result_max_chars`` in ``<agent_status>``).
    """
    values: dict[str, object] = {}
    if reason is not None:
        values["reason"] = reason
    values["limit_chars"] = limit_chars
    values["original_chars"] = original_chars
    return f"<{TRUNCATED_ELEMENT}{attributes(values)} />"


def clipped_text(value: object, limit: int, *, reason: str | None = None) -> str:
    """Escape ``value`` as element text, clipped to ``limit`` characters.

    The kept text never exceeds ``limit`` characters; a clipped value is
    followed by one ``<truncated .../>`` element so the cut is structural and
    visible.
    """
    text = str(value)
    if len(text) <= limit:
        return xml_text(text)
    kept = text[: max(0, limit)].rstrip()
    return xml_text(kept) + truncated_element(
        limit_chars=limit,
        original_chars=len(text),
        reason=reason,
    )


def clipped_cdata(value: str, limit: int, *, reason: str | None = None) -> str:
    """Verbatim element text (``cdata_text``), clipped to ``limit`` characters.

    Unlike ``clipped_text`` nothing is escaped and the kept text is not
    stripped, so it is exactly the first ``limit`` characters of ``value``; a
    clipped value is followed by one ``<truncated .../>`` element.
    """
    if len(value) <= limit:
        return cdata_text(value)
    return cdata_text(value[: max(0, limit)]) + truncated_element(
        limit_chars=limit,
        original_chars=len(value),
        reason=reason,
    )


_MARKUP_TOKEN = re.compile(r"<!\[CDATA\[.*?\]\]>|<[^<>]*>|[^<]+|<", re.DOTALL)
_TAG_NAME = re.compile(r"<\s*([A-Za-z_][\w.\-]*)")
_CLOSING_NAME = re.compile(r"<\s*/\s*([A-Za-z_][\w.\-]*)\s*>")
_PARTIAL_ENTITY = re.compile(r"&[#\w]*$")


def clip_markup(markup: str, limit: int, *, reason: str | None = None) -> str:
    """Clip well-formed XML markup to ``limit`` characters and keep it well-formed.

    The cut happens between tags or inside element text (never inside a tag or
    an entity); every element still open at the cut is closed, and one
    ``<truncated .../>`` element marks the cut where it happened. When the input
    is not well-formed markup (for example a legacy row clipped by an older
    release), it falls back to the plain-text :func:`clip` so nothing breaks
    further. The result exceeds ``limit`` only when ``limit`` is smaller than
    the marker plus the closing tags it must keep.
    """
    if len(markup) <= limit:
        return markup
    tokens = _MARKUP_TOKEN.findall(markup)
    if not _well_nested(tokens):
        return clip(markup, limit)
    marker = truncated_element(limit_chars=limit, original_chars=len(markup), reason=reason)
    out: list[str] = []
    stack: list[str] = []
    size = 0

    def closing(names: list[str]) -> str:
        return "".join(f"</{name}>" for name in reversed(names))

    for token in tokens:
        if token.startswith("<") and not token.startswith("<![CDATA["):
            next_stack = _next_stack(stack, token)
            if size + len(token) + len(marker) + len(closing(next_stack)) > limit:
                break
            out.append(token)
            size += len(token)
            stack = next_stack
            continue
        room = limit - size - len(marker) - len(closing(stack))
        if len(token) <= room:
            out.append(token)
            size += len(token)
            continue
        if not token.startswith("<![CDATA["):
            cut = _PARTIAL_ENTITY.sub("", token[: max(0, room)]).rstrip()
            out.append(cut)
        break
    return "".join(out) + marker + closing(stack)


def _next_stack(stack: list[str], token: str) -> list[str]:
    if token.startswith("</"):
        return stack[:-1]
    if token.endswith("/>") or token.startswith(("<?", "<!")):
        return stack
    match = _TAG_NAME.match(token)
    return [*stack, match.group(1)] if match is not None else stack


def _well_nested(pieces: list[str]) -> bool:
    """Return whether the tokens form properly nested markup."""
    stack: list[str] = []
    for piece in pieces:
        if piece == "<":
            return False
        if not piece.startswith("<") or piece.startswith(("<![CDATA[", "<?", "<!--")):
            continue
        if piece.startswith("</"):
            match = _CLOSING_NAME.fullmatch(piece)
            if match is None or not stack or stack[-1] != match.group(1):
                return False
            stack.pop()
            continue
        if piece.endswith("/>"):
            continue
        match = _TAG_NAME.match(piece)
        if match is None:
            return False
        stack.append(match.group(1))
    return not stack


def cdata_text(value: str) -> str:
    """Return ``value`` as verbatim element text that stays well-formed XML.

    Text without ``<``, ``&``, or ``]]>`` is already valid element text and is
    returned unchanged. Anything else is wrapped in a CDATA section (a literal
    ``]]>`` is split across two sections), so the reader sees the exact original
    characters without entity escapes.
    """
    if "<" not in value and "&" not in value and "]]>" not in value:
        return value
    return "<![CDATA[" + value.replace("]]>", "]]]]><![CDATA[>") + "]]>"
