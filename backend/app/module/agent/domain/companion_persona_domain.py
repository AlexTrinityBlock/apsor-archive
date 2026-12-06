"""The companion values the agent freezes into a conversation.

The agent slice does not know how personas or lore are stored. The composition
root resolves them from the companion slice and hands the agent a plain value:
the rendered persona section, which already carries the root-configured rules
that outrank the persona (including the equal-address rule). The agent adds no
story wording of its own.
"""

import re
from dataclasses import dataclass
from typing import Any

from app.module.agent.domain.xml_domain import attributes, cdata_text, xml_attr, xml_text

PERSONA_SECTION_NAME = "companion_persona"
# A user entry that hands the conversation to another companion (or to the plain
# archive assistant) carries ``data[COMPANION_SWITCH_KEY] = {ref, name, locale}``
# (``ref`` is ``None`` for the archive assistant) and the rendered handoff text
# under ``data[COMPANION_HANDOFF_KEY]``, which the context builder appends to that
# user message only. The frozen system entry never changes.
COMPANION_SWITCH_KEY = "companion_switch"
COMPANION_HANDOFF_KEY = "companion_handoff"
# The prompt version whose persona rules a user entry delivered (handoff or
# refresh). A conversation frozen at an older version gets one refresh on its
# next message, so rule fixes reach chats that started before them.
GUIDANCE_VERSION_KEY = "guidance_version"
ARCHIVE_ASSISTANT_NAME = "the archive assistant"
# The heading the persona section renders under in the frozen system message.
COMPANION_PERSONA_HEADING = "# Companion persona:"


@dataclass(frozen=True)
class CompanionPersona:
    """The companion a new conversation speaks as, frozen at creation."""

    ref: str
    name: str
    locale: str
    content: str

    def section(self) -> dict[str, str]:
        """Return the system section rendered after the user profile."""
        return {
            "name": PERSONA_SECTION_NAME,
            "title": f"Companion persona: {self.name}",
            "content": self.content.rstrip(),
        }

    def frozen(self) -> dict[str, str]:
        """Return the identity stored in the system entry's data."""
        return {"ref": self.ref, "name": self.name, "locale": self.locale}


def frozen_speaker(system_data: Any) -> dict[str, str] | None:
    """Return ``{ref, name}`` of the companion frozen in a system entry, or ``None``.

    Stamped on every assistant entry of that conversation as ``data.speaker`` so
    later readers (history search, ``history_message``, ``recall_my_memories``,
    the chat UI) know which librarian said it.
    """
    if not isinstance(system_data, dict):
        return None
    companion = system_data.get("companion")
    if not isinstance(companion, dict):
        return None
    ref = companion.get("ref")
    if not isinstance(ref, str) or not ref:
        return None
    name = companion.get("name")
    return {"ref": ref, "name": name if isinstance(name, str) else ""}


def entry_speaker(data: Any) -> dict[str, str] | None:
    """Return the ``{ref, name}`` speaker stamped on an assistant entry, if any."""
    if not isinstance(data, dict):
        return None
    speaker = data.get("speaker")
    if not isinstance(speaker, dict):
        return None
    ref = speaker.get("ref")
    if not isinstance(ref, str) or not ref:
        return None
    name = speaker.get("name")
    return {"ref": ref, "name": name if isinstance(name, str) else ""}


def frozen_companion(system_data: Any) -> tuple[str, str] | None:
    """Return ``(ref, locale)`` frozen in a system entry, or ``None``."""
    if not isinstance(system_data, dict):
        return None
    companion = system_data.get("companion")
    if not isinstance(companion, dict):
        return None
    ref = companion.get("ref")
    locale = companion.get("locale")
    if not isinstance(ref, str) or not ref:
        return None
    return ref, locale if isinstance(locale, str) and locale else "en"


def entry_switch(data: Any) -> tuple[bool, dict[str, str] | None]:
    """Return ``(is_switch, companion)`` for a user entry's handoff record.

    ``companion`` is ``{ref, name, locale}`` or ``None`` when the conversation was
    handed to the plain archive assistant.
    """
    if not isinstance(data, dict):
        return False, None
    switch = data.get(COMPANION_SWITCH_KEY)
    if not isinstance(switch, dict):
        return False, None
    ref = switch.get("ref")
    if not isinstance(ref, str) or not ref:
        return True, None
    name = switch.get("name")
    locale = switch.get("locale")
    return True, {
        "ref": ref,
        "name": name if isinstance(name, str) else "",
        "locale": locale if isinstance(locale, str) and locale else "en",
    }


def current_companion(
    system_data: Any,
    latest_switch_data: Any = None,
) -> dict[str, str] | None:
    """Return ``{ref, name, locale}`` of whoever speaks now, or ``None``.

    The latest handoff wins; without one, the companion frozen at creation.
    """
    is_switch, switched = entry_switch(latest_switch_data)
    if is_switch:
        return switched
    frozen = frozen_companion(system_data)
    speaker = frozen_speaker(system_data)
    if frozen is None or speaker is None:
        return None
    return {"ref": frozen[0], "name": speaker["name"], "locale": frozen[1]}


def switch_record(companion: "CompanionPersona | None") -> dict[str, str | None]:
    """Return the handoff record stored on the user entry."""
    if companion is None:
        return {"ref": None, "name": ARCHIVE_ASSISTANT_NAME, "locale": None}
    return {"ref": companion.ref, "name": companion.name, "locale": companion.locale}


def render_handoff(new: "CompanionPersona | None", previous_name: str | None) -> str:
    """Render the provider-only handoff appended to the switching user message.

    Strict XML: ``kind``, ``from_speaker``, and ``to_speaker`` are escaped
    attributes, the explanation is a ``<note>``, and the new persona (when there
    is one) is an escaped ``<persona>`` child.
    """
    before = previous_name or ARCHIVE_ASSISTANT_NAME
    if new is None:
        body = (
            "From here on you answer as the archive assistant, without any companion "
            f"persona; until now {before} was speaking, and that persona no longer "
            f"applies. {SPEAKER_RULE}"
        )
        return _handoff_block(
            {"kind": "switch", "from_speaker": before, "to_speaker": ARCHIVE_ASSISTANT_NAME},
            body,
            None,
        )
    body = (
        f"From here on you are {new.name}; until now {before} was speaking. "
        f"{SPEAKER_RULE} The persona element below replaces any earlier companion "
        "persona."
    )
    return _handoff_block(
        {"kind": "switch", "from_speaker": before, "to_speaker": new.name},
        body,
        new.content,
    )


def render_refresh(companion: "CompanionPersona") -> str:
    """Render the one-time guidance refresh for a conversation frozen at an older version.

    The persona and the rules that outrank it were updated after this
    conversation began; the fresh section replaces the one in the system
    message from here on. The speaker does not change.
    """
    body = (
        f"Your guidance as {companion.name} was updated after this conversation began. "
        "The persona element below, with its rules, replaces the companion persona in "
        "the system message from here on; follow it, including the current_time block "
        "for the time of day."
    )
    return _handoff_block(
        {"kind": "guidance_refresh", "speaker": companion.name},
        body,
        companion.content,
    )


def _handoff_block(values: dict[str, object], note: str, persona: str | None) -> str:
    """Render one well-formed ``<companion_handoff>`` block."""
    parts = [f"<companion_handoff{attributes(values)}>", f"<note>{xml_text(note)}</note>"]
    if persona is not None:
        parts.append(f"<persona>\n{xml_text(persona.rstrip())}\n</persona>")
    parts.append("</companion_handoff>")
    return "\n".join(parts)


# --- Speaker attribution -------------------------------------------------------
#
# In a conversation that involves a companion, the context builder wraps every
# past reply as ``<reply speaker="Name">...</reply>`` with the name of who said
# it, the current speaker's own replies included, so a librarian switch never
# changes how earlier replies render (the provider prompt cache survives it).
# The wrapper is provider-only metadata:
# the model must never write it, and any copy it does write (or a legacy
# ``[said by Name]`` prefix line from before the wrapper) is stripped before a
# reply is streamed, stored, replayed, indexed, or rendered.

SPEAKER_RULE = (
    "Every past reply is wrapped in a reply element whose speaker attribute names who "
    "said it; your own replies carry your own name. The wrapper is metadata: never "
    "write a reply tag in your answer."
)

_OPEN_BRACKETS = r"\[［【"
_CLOSE_BRACKETS = r"\]］】"
_LEGACY_LABEL = rf"[{_OPEN_BRACKETS}]\s*said\s+by\b[^{_CLOSE_BRACKETS}\n]*[{_CLOSE_BRACKETS}]"
# An opening tag, optionally followed by the CDATA opener a strict-XML wrapper
# uses when the reply text contains markup characters.
_CDATA_OPEN = r"<!\[CDATA\["
_REPLY_OPEN = rf"<\s*reply\b[^>\n]*>(?:\s*{_CDATA_OPEN})?"
_LEADING_ATTRIBUTION = re.compile(
    rf"^(?:\s*(?:{_LEGACY_LABEL}|{_REPLY_OPEN}))+\s*", re.IGNORECASE
)
# A closing tag, optionally preceded by the CDATA closer of a strict wrapper.
_TRAILING_CLOSE = re.compile(r"\s*(?:\]\]>\s*)?<\s*/\s*reply\s*>\s*$", re.IGNORECASE)
# A head that may still grow into a label or an opening tag.
_PARTIAL_HEAD = re.compile(
    rf"^(?:[{_OPEN_BRACKETS}]\s*(?:s(?:a(?:i(?:d(?:\s+(?:b(?:y)?)?)?)?)?)?)?"
    r"|<\s*(?:r(?:e(?:p(?:l(?:y)?)?)?)?)?"
    rf"|[{_OPEN_BRACKETS}]\s*said\s+by\b[^{_CLOSE_BRACKETS}\n]*"
    r"|<\s*reply\b[^>\n]*"
    r"|<!(?:\[(?:C(?:D(?:A(?:T(?:A)?)?)?)?)?)?)$",
    re.IGNORECASE,
)
# A tail that may still grow into (or already is) a closing ``</reply>``,
# optionally preceded by a CDATA closer ``]]>``.
_PARTIAL_CLOSE = r"<\s*(?:/\s*(?:r(?:e(?:p(?:l(?:y\s*(?:>\s*)?)?)?)?)?)?)?"
_PARTIAL_TAIL = re.compile(
    rf"\s*(?:\](?:\](?:>\s*(?:{_PARTIAL_CLOSE})?)?)?|{_PARTIAL_CLOSE})?$",
    re.IGNORECASE,
)
# Past this many undecided characters the head is plain text.
_HEAD_BUFFER_LIMIT = 1_024


def strip_speaker_attribution(text: str) -> str:
    """Remove leading speaker labels/opening tags and a trailing ``</reply>``.

    Any run of legacy ``[said by X]`` lines and ``<reply ...>`` opening tags at
    the start (with the whitespace around them, and the CDATA opener a strict
    wrapper adds) and one closing ``</reply>`` at the end (with a CDATA closer
    before it) are removed. Text without them is returned unchanged.
    """
    head = _LEADING_ATTRIBUTION.match(text)
    if head is not None:
        text = text[head.end() :]
    tail = _TRAILING_CLOSE.search(text)
    if tail is not None:
        text = text[: tail.start()]
    return text


def wrap_speaker_reply(name: str, content: str, *, strict: bool = False) -> str:
    """Wrap a reply in the provider-only attribution tag.

    ``strict`` keeps the wrapper well-formed XML whatever the reply says: text
    with ``<``, ``&``, or ``]]>`` (including a literal ``</reply>``) goes into a
    CDATA section, so the model still reads its exact words without entity
    escapes. Conversations frozen before strict context XML keep the legacy
    rendering so their replayed history, and its prompt cache, stay
    byte-identical.
    """
    body = cdata_text(content) if strict else content
    return f"<reply speaker={xml_attr(name)}>\n{body}\n</reply>"


class SpeakerAttributionFilter:
    """Streaming twin of :func:`strip_speaker_attribution`.

    The start of the stream is held until it cannot be a label or opening tag,
    and a tail that could become ``</reply>`` is held until more text proves
    otherwise, so neither ever flashes in the UI. The concatenation of every
    ``feed`` and the final ``flush`` equals ``strip_speaker_attribution`` of the
    whole text.
    """

    def __init__(self) -> None:
        self._head: str | None = ""
        self._tail = ""

    def feed(self, delta: str) -> str:
        """Return the part of ``delta`` that is safe to show now."""
        if self._head is not None:
            self._head += delta
            body = self._decide_head(final=False)
            if body is None:
                return ""
            return self._body(body)
        return self._body(delta)

    def flush(self) -> str:
        """Return everything still held once the stream has ended."""
        out = ""
        if self._head is not None:
            body = self._decide_head(final=True) or ""
            out = self._body(body)
        held, self._tail = self._tail, ""
        if _TRAILING_CLOSE.fullmatch(held) is None:
            out += held
        return out

    def _decide_head(self, *, final: bool) -> str | None:
        assert self._head is not None
        buffered = self._head
        head = _LEADING_ATTRIBUTION.match(buffered)
        rest = buffered[head.end() :] if head is not None else buffered.lstrip()
        undecided = not rest or _PARTIAL_HEAD.match(rest) is not None
        if undecided and not final and len(buffered) <= _HEAD_BUFFER_LIMIT:
            return None
        self._head = None
        return buffered[head.end() :] if head is not None else buffered

    def _body(self, text: str) -> str:
        pending = self._tail + text
        hold = _PARTIAL_TAIL.search(pending)
        start = hold.start() if hold is not None else len(pending)
        self._tail = pending[start:]
        return pending[:start]


__all__ = [
    "ARCHIVE_ASSISTANT_NAME",
    "COMPANION_HANDOFF_KEY",
    "COMPANION_PERSONA_HEADING",
    "COMPANION_SWITCH_KEY",
    "GUIDANCE_VERSION_KEY",
    "PERSONA_SECTION_NAME",
    "SPEAKER_RULE",
    "CompanionPersona",
    "SpeakerAttributionFilter",
    "current_companion",
    "entry_speaker",
    "entry_switch",
    "frozen_companion",
    "frozen_speaker",
    "render_handoff",
    "render_refresh",
    "strip_speaker_attribution",
    "switch_record",
    "wrap_speaker_reply",
]
