"""Pure rules for the archive files a person sends with a chat message.

Chat uploads are ordinary archive files. A user entry stores only their ids
and display metadata in ``data.attachments``; the provider projection is built
at call time from those ids, so a later deletion never rewrites the stored
entry, it only adds an explicit note. The projection is a pure function of the
stored items, which files are still available, the image bytes, and whether
the model can see images, so a replayed request is byte-identical
(append-only context, KV cache).

The model sees, at the turn the message was sent:

* one ``[file:N name=".." type=".." size=..]`` line per file plus a fixed
  hint that ``read_file`` reads it in segments (never the extracted text);
* for an image the send-time model could see, the image itself, rendered by
  the ``read_file`` image renderer (``data.attachments[].image_ref``).

An item without ``file_id`` is a retired temporary chat image that could not
be moved into the archive; it is named as no longer available.
"""

import json
from collections.abc import Mapping, Sequence, Set
from dataclasses import dataclass, replace
from typing import Any

from app.module.agent.domain.agent_domain import KIND_COMPACTION, KIND_USER, TranscriptEntry
from app.module.agent.domain.tool_image_domain import (
    ToolImageRef,
    image_data_url,
    image_mime_type,
)

ATTACHMENTS_KEY = "attachments"
# Files one message may carry; the composer enforces the same limit.
MAX_CHAT_FILES_PER_MESSAGE = 8
FILES_HINT = (
    "These files were uploaded with this message and saved in the archive. Read "
    "one with read_file(file_id=...) in segments (offset, chunk, or page); never "
    "ask for the whole text at once. A new file may still be indexing: if "
    "read_file says so, try again later."
)
IMAGE_NO_VISION_TEXT = (
    "[The image of file {file_id} is not shown because the current model cannot "
    "see images.]"
)
IMAGE_UNAVAILABLE_TEXT = "[The image of file {file_id} can no longer be loaded.]"
FILE_UNAVAILABLE_TEXT = "[file {file_id} is no longer available]"
LEGACY_UNAVAILABLE_TEXT = "[chat image {name} is no longer available]"


@dataclass(frozen=True)
class ChatFile:
    """One file sent with a message, as copied into the user entry's ``data``."""

    file_id: int
    file_name: str
    mime_type: str
    size_bytes: int
    image_ref: ToolImageRef | None = None

    def to_entry_data(self) -> dict[str, Any]:
        item: dict[str, Any] = {
            "file_id": self.file_id,
            "file_name": self.file_name,
            "mime_type": self.mime_type,
            "size_bytes": self.size_bytes,
        }
        if self.image_ref is not None:
            item["image_ref"] = self.image_ref.to_data()
        return item


@dataclass(frozen=True)
class StoredChatFile:
    """One parsed ``data.attachments`` item; ``file_id`` is ``None`` for a legacy one."""

    file_id: int | None
    file_name: str
    mime_type: str
    size_bytes: int
    image_ref: ToolImageRef | None


def _int(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def stored_chat_files(entry: TranscriptEntry) -> list[StoredChatFile]:
    """The files one user entry (or a compaction carrying it) names, in order."""
    if entry.kind not in {KIND_USER, KIND_COMPACTION} or not isinstance(entry.data, dict):
        return []
    raw = entry.data.get(ATTACHMENTS_KEY)
    if not isinstance(raw, list):
        return []
    files: list[StoredChatFile] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        file_id = _int(item.get("file_id"))
        files.append(
            StoredChatFile(
                file_id=file_id if file_id is not None and file_id > 0 else None,
                file_name=str(item.get("file_name") or "file"),
                mime_type=str(item.get("mime_type") or "application/octet-stream"),
                size_bytes=max(0, _int(item.get("size_bytes")) or 0),
                image_ref=ToolImageRef.from_data(item.get("image_ref")),
            )
        )
    return files


def chat_file_ids(entries: Sequence[TranscriptEntry]) -> list[int]:
    """Every archive file id the entries name, once each, in order."""
    ids = (
        item.file_id
        for entry in entries
        for item in stored_chat_files(entry)
        if item.file_id is not None
    )
    return list(dict.fromkeys(ids))


def chat_image_refs(entries: Sequence[TranscriptEntry]) -> list[ToolImageRef]:
    """Every send-time image rendition the entries name, once each."""
    refs = (
        item.image_ref
        for entry in entries
        for item in stored_chat_files(entry)
        if item.file_id is not None and item.image_ref is not None
    )
    return list(dict.fromkeys(refs))


def chat_file_label(item: StoredChatFile) -> str:
    """The name a compaction request log uses for one file."""
    if item.file_id is None:
        return f"{item.file_name} (chat image, no longer available)"
    return f"{item.file_name} (file {item.file_id})"


def _file_line(item: StoredChatFile) -> str:
    return (
        f"[file:{item.file_id} name={json.dumps(item.file_name, ensure_ascii=False)} "
        f"type={json.dumps(item.mime_type)} size={item.size_bytes}]"
    )


def chat_files_block(
    items: Sequence[StoredChatFile],
    available: Set[int],
) -> str:
    """The text the model reads about one message's files."""
    lines = ["<chat_files>"]
    for item in items:
        if item.file_id is None:
            lines.append(
                LEGACY_UNAVAILABLE_TEXT.format(
                    name=json.dumps(item.file_name, ensure_ascii=False)
                )
            )
            continue
        line = _file_line(item)
        if item.file_id not in available:
            line = f"{line} {FILE_UNAVAILABLE_TEXT.format(file_id=item.file_id)}"
        lines.append(line)
    lines.append(FILES_HINT)
    lines.append("</chat_files>")
    return "\n".join(lines)


def apply_chat_files(
    entries: Sequence[TranscriptEntry],
    *,
    available: Set[int],
    images: Mapping[ToolImageRef, bytes | None],
    vision_enabled: bool,
) -> list[TranscriptEntry]:
    """Return entries whose first user message carries its files.

    Without an image part the message stays one string (text, a blank line,
    the files block), which every provider accepts; with one it becomes
    ``[text, files block, label, image, ...]``. The input is not mutated.
    """
    enriched: list[TranscriptEntry] = []
    for entry in entries:
        items = stored_chat_files(entry)
        if not items:
            enriched.append(entry)
            continue
        block = chat_files_block(items, available)
        extra: list[dict[str, Any]] = []
        for item in items:
            ref = item.image_ref
            if item.file_id is None or ref is None or item.file_id not in available:
                continue
            if not vision_enabled:
                text = IMAGE_NO_VISION_TEXT.format(file_id=item.file_id)
                extra.append({"type": "text", "text": text})
                continue
            data = images.get(ref)
            if data is None:
                text = IMAGE_UNAVAILABLE_TEXT.format(file_id=item.file_id)
                extra.append({"type": "text", "text": text})
                continue
            url = image_data_url(image_mime_type(data, ref.mime_type), data)
            extra.append({"type": "text", "text": f"[image of file:{item.file_id}]"})
            extra.append({"type": "image_url", "image_url": {"url": url}})
        messages = [dict(message) for message in entry.messages]
        for message in messages:
            if message.get("role") != "user":
                continue
            message["content"] = _with_files(message.get("content"), block, extra)
            break
        enriched.append(replace(entry, messages=tuple(messages)))
    return enriched


def _with_files(content: object, block: str, extra: Sequence[dict[str, Any]]) -> object:
    has_image = any(part.get("type") == "image_url" for part in extra)
    notes = [str(part["text"]) for part in extra if part.get("type") == "text"]
    if not has_image and not isinstance(content, list):
        text = content if isinstance(content, str) else ""
        tail = "\n".join([block, *notes])
        return f"{text}\n\n{tail}" if text else tail
    parts: list[dict[str, Any]] = []
    if isinstance(content, str) and content:
        parts.append({"type": "text", "text": content})
    elif isinstance(content, list):
        parts.extend(part for part in content if isinstance(part, dict))
    parts.append({"type": "text", "text": block})
    parts.extend(extra)
    return parts


__all__ = [
    "ATTACHMENTS_KEY",
    "FILES_HINT",
    "FILE_UNAVAILABLE_TEXT",
    "IMAGE_NO_VISION_TEXT",
    "IMAGE_UNAVAILABLE_TEXT",
    "LEGACY_UNAVAILABLE_TEXT",
    "MAX_CHAT_FILES_PER_MESSAGE",
    "ChatFile",
    "StoredChatFile",
    "apply_chat_files",
    "chat_file_ids",
    "chat_file_label",
    "chat_files_block",
    "chat_image_refs",
    "stored_chat_files",
]
