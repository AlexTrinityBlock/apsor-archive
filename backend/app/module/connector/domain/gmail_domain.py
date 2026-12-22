"""Pure Gmail rules: build an RFC 5322 message, and read one the API returned.

Messages are built with the standard library's ``email`` package (the default
policy refuses a header value with a line break, so a subject or an address
can never inject a header). Reading walks the payload the Gmail API returns
(``format=full``): the first ``text/plain`` part is the body, else the first
``text/html`` part converted to text; parts with a file name are listed as
attachments with their size and never decoded.
"""

import base64
import binascii
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from email.headerregistry import Address
from email.message import EmailMessage
from email.utils import getaddresses
from html.parser import HTMLParser
from typing import Any, cast

from app.module.connector.schema.google_agent_schema import GmailInlineImage

# The body text returned to the agent is cut here.
BODY_MAX_CHARS = 20_000
SNIPPET_MAX_CHARS = 400
MAX_RECIPIENTS = 50
SUMMARY_HEADERS: tuple[str, ...] = ("From", "To", "Cc", "Subject", "Date")
THREAD_HEADERS: tuple[str, ...] = (
    "From",
    "Reply-To",
    "To",
    "Cc",
    "Subject",
    "Date",
    "Message-ID",
    "References",
)
_BLOCK_TAGS = frozenset(
    {
        "address",
        "article",
        "blockquote",
        "br",
        "dd",
        "div",
        "dl",
        "dt",
        "footer",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "header",
        "hr",
        "li",
        "ol",
        "p",
        "pre",
        "section",
        "table",
        "tr",
        "ul",
    }
)
_SKIPPED_TAGS = frozenset({"head", "script", "style", "template", "noscript", "title"})
_SPACES = re.compile(r"[ \t\r\f\v ]+")
_BLANK_LINES = re.compile(r"\n{3,}")


class MessageInputError(ValueError):
    """A recipient, subject, or body the message cannot carry."""


class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _SKIPPED_TAGS:
            self._skip_depth += 1
        elif tag in _BLOCK_TAGS:
            self.parts.append("\n")
        elif tag == "td":
            self.parts.append(" ")

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _BLOCK_TAGS:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in _SKIPPED_TAGS:
            self._skip_depth = max(0, self._skip_depth - 1)
        elif tag in _BLOCK_TAGS:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self._skip_depth == 0:
            self.parts.append(data)


def html_to_text(html: str) -> str:
    """Readable text of an HTML mail body: no markup, scripts, or styles."""
    parser = _TextExtractor()
    parser.feed(html)
    parser.close()
    lines = [_SPACES.sub(" ", line).strip() for line in "".join(parser.parts).split("\n")]
    return _BLANK_LINES.sub("\n\n", "\n".join(lines)).strip()


def clip(text: str, limit: int) -> tuple[str, bool]:
    if len(text) <= limit:
        return text, False
    return text[:limit], True


def _decode_data(data: object) -> bytes:
    if not isinstance(data, str) or not data:
        return b""
    try:
        return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))
    except (binascii.Error, ValueError):
        return b""


def _charset(part: Mapping[str, Any]) -> str:
    for header in part.get("headers") or []:
        if str(header.get("name", "")).lower() == "content-type":
            match = re.search(r"charset=\"?([A-Za-z0-9_.:-]+)", str(header.get("value", "")))
            if match:
                return match.group(1)
    return "utf-8"


def _text_of(part: Mapping[str, Any]) -> str:
    raw = _decode_data((part.get("body") or {}).get("data"))
    try:
        return raw.decode(_charset(part), errors="replace")
    except LookupError:
        return raw.decode("utf-8", errors="replace")


def header_map(payload: Mapping[str, Any] | None) -> dict[str, str]:
    """The message's top-level headers by lower-case name (the first of each)."""
    headers: dict[str, str] = {}
    for header in (payload or {}).get("headers") or []:
        name = str(header.get("name", "")).lower()
        if name and name not in headers:
            headers[name] = str(header.get("value", ""))
    return headers


@dataclass(frozen=True)
class AttachmentInfo:
    name: str
    mime_type: str
    size: int


@dataclass
class _Walk:
    plain: str | None = None
    html: str | None = None
    attachments: list[AttachmentInfo] = field(default_factory=list)


def _walk(part: Mapping[str, Any], found: _Walk, depth: int = 0) -> None:
    if depth > 30:
        return
    mime_type = str(part.get("mimeType", "")).lower()
    filename = str(part.get("filename") or "")
    body = part.get("body") or {}
    if filename:
        found.attachments.append(
            AttachmentInfo(
                name=filename,
                mime_type=mime_type or "application/octet-stream",
                size=int(body.get("size") or 0),
            )
        )
        return
    if mime_type == "text/plain" and found.plain is None and body.get("data"):
        found.plain = _text_of(part)
    elif mime_type == "text/html" and found.html is None and body.get("data"):
        found.html = _text_of(part)
    for child in part.get("parts") or []:
        if isinstance(child, Mapping):
            _walk(child, found, depth + 1)


@dataclass(frozen=True)
class MessageBody:
    text: str
    source_format: str
    truncated: bool
    attachments: tuple[AttachmentInfo, ...]


def message_body(payload: Mapping[str, Any] | None, limit: int = BODY_MAX_CHARS) -> MessageBody:
    """The plain-text body (HTML converted) and the attachment list."""
    found = _Walk()
    if payload:
        _walk(payload, found)
    if found.plain is not None:
        text, source = found.plain.replace("\r\n", "\n").strip(), "plain"
    elif found.html is not None:
        text, source = html_to_text(found.html), "html"
    else:
        text, source = "", "none"
    clipped, truncated = clip(text, limit)
    return MessageBody(
        text=clipped,
        source_format=source,
        truncated=truncated,
        attachments=tuple(found.attachments),
    )


def _addresses(values: Sequence[str] | None) -> list[Address]:
    result: list[Address] = []
    for raw in values or []:
        if "\r" in raw or "\n" in raw:
            raise MessageInputError("An address must not contain a line break.")
        for name, address in getaddresses([raw]):
            address = address.strip()
            if not address or "@" not in address or address.count("@") != 1:
                raise MessageInputError(f"{raw!r} is not an email address.")
            local, domain = address.split("@")
            if not local or not domain or any(char.isspace() for char in address):
                raise MessageInputError(f"{raw!r} is not an email address.")
            result.append(Address(display_name=name, addr_spec=address))
    if len(result) > MAX_RECIPIENTS:
        raise MessageInputError(f"At most {MAX_RECIPIENTS} recipients per field.")
    return result


def recipients(values: Sequence[str] | None) -> list[str]:
    """Validated addresses as display strings."""
    return [str(item) for item in _addresses(values)]


def addr_specs(values: Sequence[str] | None) -> list[str]:
    """Validated bare addresses (``name@example.com``), display names dropped."""
    return [item.addr_spec for item in _addresses(values)]


def build_raw_message(
    *,
    to: Sequence[str],
    subject: str,
    body: str,
    cc: Sequence[str] | None = None,
    in_reply_to: str | None = None,
    references: str | None = None,
    html: bool = False,
    inline_images: Sequence[GmailInlineImage] = (),
) -> str:
    """The base64url RFC 5322 message the Gmail API's ``raw`` field takes.

    An HTML body goes out as ``multipart/alternative``: a plain-text copy
    converted from it, then the HTML itself. With inline images the HTML
    part becomes ``multipart/related``: the HTML, then each image with its
    ``Content-ID`` and ``Content-Disposition: inline``.
    """
    to_addresses = _addresses(to)
    if not to_addresses:
        raise MessageInputError("At least one recipient is required.")
    if "\r" in subject or "\n" in subject:
        raise MessageInputError("The subject must be one line.")
    message = EmailMessage()
    message["To"] = to_addresses
    cc_addresses = _addresses(cc)
    if cc_addresses:
        message["Cc"] = cc_addresses
    message["Subject"] = subject
    for name, value in (("In-Reply-To", in_reply_to), ("References", references)):
        if value:
            if "\r" in value or "\n" in value:
                raise MessageInputError("A threading header must be one line.")
            message[name] = value
    if inline_images and not html:
        raise MessageInputError("Inline images need an HTML body.")
    if html:
        message.set_content(html_to_text(body))
        message.add_alternative(body, subtype="html")
        html_part = cast(
            EmailMessage,
            next(part for part in message.iter_parts() if part.get_content_type() == "text/html"),
        )
        for image in inline_images:
            maintype, _, subtype = image.mime_type.partition("/")
            html_part.add_related(
                image.data,
                maintype=maintype,
                subtype=subtype,
                cid=f"<{image.content_id}>",
                disposition="inline",
                filename=image.filename,
                headers=[f"X-Attachment-Id: {attachment_id(image.content_id)}"],
            )
    else:
        message.set_content(body)
    return base64.urlsafe_b64encode(message.as_bytes()).decode("ascii")


def attachment_id(content_id: str) -> str:
    """The ``X-Attachment-Id`` of an inline part, unique like its Content-ID.

    Gmail names its own inline parts this way (``ii_...``) and matches them by
    it, so an id of our own keeps two parts of one message from being taken
    for the same attachment.
    """
    local = content_id.split("@", 1)[0]
    return f"ii_{''.join(char for char in local if char.isalnum())[:32]}"


def prefixed_subject(prefix: str, subject: str) -> str:
    """``Re: x`` / ``Fwd: x`` unless the subject already starts with the prefix."""
    stripped = subject.strip()
    if stripped.lower().startswith(prefix.lower()):
        return stripped
    return f"{prefix} {stripped}".strip()


def thread_references(headers: Mapping[str, str]) -> tuple[str | None, str | None]:
    """``(In-Reply-To, References)`` for a reply to a message with these headers."""
    message_id = headers.get("message-id", "").strip()
    if not message_id:
        return None, None
    earlier = " ".join(headers.get("references", "").split())
    references = f"{earlier} {message_id}".strip() if earlier else message_id
    return message_id, references


def reply_recipients(headers: Mapping[str, str]) -> list[str]:
    """Who a reply goes to by default: Reply-To, else From."""
    target = headers.get("reply-to") or headers.get("from") or ""
    return [target] if target else []


def forward_body(note: str, headers: Mapping[str, str], original: str) -> str:
    """The forwarded message: the note, then the original's headers and text."""
    lines = [note.rstrip(), "", "---------- Forwarded message ---------"]
    for label, key in (("From", "from"), ("Date", "date"), ("Subject", "subject"), ("To", "to")):
        if headers.get(key):
            lines.append(f"{label}: {headers[key]}")
    lines.extend(["", original])
    return "\n".join(lines).lstrip("\n")


SYSTEM_LABELS = frozenset(
    {
        "INBOX",
        "UNREAD",
        "STARRED",
        "IMPORTANT",
        "SPAM",
        "TRASH",
        "SENT",
        "DRAFT",
        "CATEGORY_PERSONAL",
        "CATEGORY_SOCIAL",
        "CATEGORY_PROMOTIONS",
        "CATEGORY_UPDATES",
        "CATEGORY_FORUMS",
    }
)


def resolve_labels(
    names: Iterable[str],
    labels: Iterable[Mapping[str, Any]],
) -> tuple[list[str], list[str]]:
    """Label ids for names or ids (case-insensitive), and the names not found."""
    by_key: dict[str, str] = {}
    for label in labels:
        label_id = str(label.get("id", ""))
        if not label_id:
            continue
        by_key[label_id.lower()] = label_id
        by_key.setdefault(str(label.get("name", "")).lower(), label_id)
    resolved: list[str] = []
    missing: list[str] = []
    for name in names:
        key = name.strip().lower()
        if key.upper() in SYSTEM_LABELS:
            resolved.append(key.upper())
        elif key in by_key:
            resolved.append(by_key[key])
        else:
            missing.append(name)
    return list(dict.fromkeys(resolved)), missing


__all__ = [
    "BODY_MAX_CHARS",
    "SNIPPET_MAX_CHARS",
    "SUMMARY_HEADERS",
    "THREAD_HEADERS",
    "AttachmentInfo",
    "MessageBody",
    "MessageInputError",
    "addr_specs",
    "attachment_id",
    "build_raw_message",
    "clip",
    "forward_body",
    "header_map",
    "html_to_text",
    "message_body",
    "prefixed_subject",
    "recipients",
    "reply_recipients",
    "resolve_labels",
    "thread_references",
]
