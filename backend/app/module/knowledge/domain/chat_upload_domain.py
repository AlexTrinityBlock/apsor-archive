"""Pure naming rules for files uploaded from the chat composer.

Chat uploads are ordinary archive files saved in the account's chat-upload
system folder (``folder.system_role = 'chat_upload'``, always at
``/Chat uploads``; see ``system_folder_domain``). This module cleans an
uploaded file's name and numbers it when the name is taken.
"""

import unicodedata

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


def numbered_file_name(name: str, number: int) -> str:
    """``a.png``, then ``a (2).png``: the number goes before the extension."""
    if number <= 1:
        return name
    stem, dot, suffix = name.rpartition(".")
    if not dot or not stem:
        return f"{name} ({number})"
    return f"{stem} ({number}).{suffix}"


__all__ = [
    "MAX_NAME_ATTEMPTS",
    "chat_upload_file_name",
    "numbered_file_name",
]
