"""Pure naming rules for files uploaded from the chat composer.

Chat uploads are ordinary archive files saved in the account's chat-upload
folder (``folder.system_role = 'chat_upload'``). The folder is created on the
first upload under the name the composer sends in the person's interface
language (the frontend owns that copy); this module only validates it and
picks a name that is free.
"""

import unicodedata

# The folder name used when the client sends none or an invalid one (and by
# the one-time backfill of the retired temporary chat images).
DEFAULT_CHAT_UPLOAD_FOLDER_NAME = "Chat uploads"
CHAT_UPLOAD_FOLDER_NAME_MAX_CHARS = 120
# How many " (n)" variants are tried before a name is refused as taken.
MAX_NAME_ATTEMPTS = 200
_DEFAULT_FILE_STEM = "upload"
# Room is left for a " (n)" suffix within the 255-character segment limit.
_MAX_FILE_NAME_CHARS = 240
_MAX_SUFFIX_CHARS = 16


def _clean(raw: str | None) -> str:
    value = unicodedata.normalize("NFC", raw or "").replace("\x00", "")
    value = "".join(ch for ch in value if ord(ch) >= 32 and ord(ch) != 127)
    return value.strip()


def chat_upload_folder_name(raw: str | None) -> str:
    """One safe folder segment from the client's localized name, else the default."""
    value = _clean(raw)
    if (
        not value
        or "/" in value
        or "\\" in value
        or value in {".", ".."}
        or len(value) > CHAT_UPLOAD_FOLDER_NAME_MAX_CHARS
    ):
        return DEFAULT_CHAT_UPLOAD_FOLDER_NAME
    return value


def chat_upload_file_name(raw: str | None) -> str:
    """The basename of an uploaded file, without control characters."""
    value = _clean((raw or "").replace("\\", "/")).rsplit("/", 1)[-1].strip()
    if value in {"", ".", ".."}:
        return _DEFAULT_FILE_STEM
    if len(value) <= _MAX_FILE_NAME_CHARS:
        return value
    # A long name is cut in its stem, so the extension (and the type) survives.
    stem, dot, suffix = value.rpartition(".")
    if dot and stem and len(suffix) <= _MAX_SUFFIX_CHARS:
        return f"{stem[: _MAX_FILE_NAME_CHARS - len(suffix) - 1]}.{suffix}"
    return value[:_MAX_FILE_NAME_CHARS]


def numbered_folder_name(name: str, number: int) -> str:
    """``name`` for the first attempt, then ``name (2)``, ``name (3)``, ..."""
    return name if number <= 1 else f"{name} ({number})"


def numbered_file_name(name: str, number: int) -> str:
    """``a.png``, then ``a (2).png``: the number goes before the extension."""
    if number <= 1:
        return name
    stem, dot, suffix = name.rpartition(".")
    if not dot or not stem:
        return f"{name} ({number})"
    return f"{stem} ({number}).{suffix}"


__all__ = [
    "CHAT_UPLOAD_FOLDER_NAME_MAX_CHARS",
    "DEFAULT_CHAT_UPLOAD_FOLDER_NAME",
    "MAX_NAME_ATTEMPTS",
    "chat_upload_file_name",
    "chat_upload_folder_name",
    "numbered_file_name",
    "numbered_folder_name",
]
