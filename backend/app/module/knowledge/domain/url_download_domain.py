"""Pure rules of a URL download: which URL, which name, how far along.

The URL text check is the first line only. The worker resolves the host
itself, refuses the whole download if any address is not public, and pins the
connection to the vetted address (``app.infrastructure.net.url_fetcher``);
every redirect hop is checked again there. Whether a host or address is public
is decided by the shared :mod:`app.shared.net.address_policy`.
"""

import mimetypes
import unicodedata
from email.message import Message
from urllib.parse import SplitResult, unquote, urlsplit, urlunsplit

from app.module.knowledge.domain.path_domain import (
    InvalidPathValueError,
    normalize_directory_path,
    normalize_file_path,
)
from app.module.knowledge.domain.system_folder_domain import (
    FOLDER_ROLE_DOWNLOADS,
    system_folder_path,
)
from app.module.knowledge.exception.domain_error import (
    InvalidPathError,
    UrlDownloadBlockedAddressError,
    UrlDownloadInvalidUrlError,
    UrlDownloadUnsupportedTypeError,
)
from app.module.knowledge.protocol.url_download_protocol import IngestProgress
from app.module.knowledge.schema.url_download_schema import (
    UrlDownloadIngestSchema,
    UrlDownloadIngestStage,
)
from app.shared.net.address_policy import (
    canonical_host,
    ends_in_number,
    is_blocked_hostname,
    is_public,
    literal_address,
)

URL_MAX_CHARS = 2_048
# Without a folder, a download lands in the ``downloads`` system folder.
DEFAULT_DOWNLOAD_FOLDER = system_folder_path(FOLDER_ROLE_DOWNLOADS)
DEFAULT_FILE_STEM = "download"
# Room is left for a " (n)" suffix within the 255-character segment limit.
FILE_NAME_MAX_CHARS = 240
_MAX_SUFFIX_CHARS = 16
_ALLOWED_SCHEMES = frozenset({"http", "https"})
# The first matching type wins where mimetypes knows several extensions.
_PREFERRED_EXTENSIONS = {
    "text/plain": ".txt",
    "text/html": ".html",
    "text/markdown": ".md",
    "text/csv": ".csv",
    "image/jpeg": ".jpg",
    "application/json": ".json",
    "application/xml": ".xml",
    "text/xml": ".xml",
    "image/svg+xml": ".svg",
}


def validate_download_url(raw: str) -> str:
    """Return the normalized URL, or raise a stable download error.

    A URL with credentials, a non-http(s) scheme, a reserved name, or a
    literal non-public address is refused here; a name is resolved and
    checked by the worker. The fragment is dropped (never sent).
    """
    value = raw.strip()
    if not value or len(value) > URL_MAX_CHARS:
        raise UrlDownloadInvalidUrlError(f"The URL must have 1 to {URL_MAX_CHARS} characters.")
    if any(character.isspace() or ord(character) < 0x20 for character in value):
        raise UrlDownloadInvalidUrlError("The URL must not contain spaces or control characters.")
    try:
        parts = urlsplit(value)
    except ValueError as exc:
        raise UrlDownloadInvalidUrlError("The URL could not be read.") from exc
    scheme = parts.scheme.lower()
    if scheme not in _ALLOWED_SCHEMES:
        raise UrlDownloadInvalidUrlError("Only http and https URLs can be downloaded.")
    if parts.username is not None or parts.password is not None:
        raise UrlDownloadInvalidUrlError("The URL must not contain a user name or password.")
    host = parts.hostname
    if not host:
        raise UrlDownloadInvalidUrlError("The URL has no host name.")
    try:
        normalized_host = canonical_host(host)
    except ValueError as exc:
        raise UrlDownloadInvalidUrlError("The URL's host is not a valid name or address.") from exc
    if not normalized_host:
        raise UrlDownloadInvalidUrlError("The URL has no host name.")
    if is_blocked_hostname(normalized_host):
        raise UrlDownloadBlockedAddressError(
            "The URL names a local or private host, which the archive does not download from."
        )
    address = literal_address(normalized_host)
    if address is None:
        if ends_in_number(normalized_host):
            raise UrlDownloadInvalidUrlError("The URL's host is not a valid name or address.")
    elif not is_public(address):
        raise UrlDownloadBlockedAddressError(
            "The URL names a private or special-use address, which the archive does "
            "not download from."
        )
    else:
        normalized_host = str(address)
    try:
        port = parts.port
    except ValueError as exc:
        raise UrlDownloadInvalidUrlError("The URL's port is invalid.") from exc
    if port is not None and port == (80 if scheme == "http" else 443):
        port = None
    netloc = f"[{normalized_host}]" if ":" in normalized_host else normalized_host
    if port is not None:
        netloc = f"{netloc}:{port}"
    return urlunsplit(
        SplitResult(
            scheme=scheme,
            netloc=netloc,
            path=parts.path or "/",
            query=parts.query,
            fragment="",
        )
    )


def url_host(url: str) -> str:
    """The host of a normalized URL (for display and logs)."""
    try:
        return urlsplit(url).hostname or ""
    except ValueError:
        return ""


def log_url(url: str) -> str:
    """The scheme and host only: paths and queries may carry tokens."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return "<invalid>"
    return f"{parts.scheme}://{parts.hostname or ''}"


def normalize_folder(raw: str | None) -> str:
    """The destination folder (the ``downloads`` system folder when none is given)."""
    if raw is None or not raw.strip():
        return DEFAULT_DOWNLOAD_FOLDER
    try:
        return normalize_directory_path(raw)
    except InvalidPathValueError as exc:
        raise InvalidPathError(str(exc)) from exc


def clean_file_name(raw: str | None) -> str | None:
    """One safe file name segment, or ``None`` when nothing usable is left.

    Control characters go, a path keeps only its last segment, and a long
    name is cut in its stem so the extension survives.
    """
    value = unicodedata.normalize("NFC", raw or "").replace("\x00", "")
    value = "".join(ch for ch in value if ord(ch) >= 32 and ord(ch) != 127)
    value = value.replace("\\", "/").rsplit("/", 1)[-1].strip().strip(".").strip()
    if not value or value in {".", ".."}:
        return None
    if len(value) > FILE_NAME_MAX_CHARS:
        stem, dot, suffix = value.rpartition(".")
        if dot and stem and len(suffix) <= _MAX_SUFFIX_CHARS:
            value = f"{stem[: FILE_NAME_MAX_CHARS - len(suffix) - 1]}.{suffix}"
        else:
            value = value[:FILE_NAME_MAX_CHARS]
    return value


def file_name_from_url(url: str) -> str | None:
    """The URL path's last segment, percent-decoded, if it names anything."""
    try:
        path = urlsplit(url).path
    except ValueError:
        return None
    segment = path.rstrip("/").rsplit("/", 1)[-1] if path else ""
    return clean_file_name(unquote(segment)) if segment else None


def file_name_from_disposition(header: str | None) -> str | None:
    """The file name a ``Content-Disposition`` header gives (RFC 6266 / 2231)."""
    if not header:
        return None
    message = Message()
    message["content-disposition"] = header
    try:
        name = message.get_filename()
    except (ValueError, LookupError, UnicodeError):
        return None
    return clean_file_name(name) if name else None


def name_suffix(name: str) -> str:
    """The lower-case extension of a file name, with its dot, or ``""``."""
    stem, dot, suffix = name.rpartition(".")
    return f".{suffix.lower()}" if dot and stem and suffix else ""


def media_type(content_type: str | None) -> str | None:
    """The bare media type of a ``Content-Type`` header (``text/html``)."""
    if not content_type:
        return None
    value = content_type.split(";", 1)[0].strip().lower()
    return value or None


def extension_for_type(content_type: str | None) -> str:
    """The usual extension of a media type, or ``""``."""
    kind = media_type(content_type)
    if kind is None:
        return ""
    preferred = _PREFERRED_EXTENSIONS.get(kind)
    if preferred is not None:
        return preferred
    return (mimetypes.guess_extension(kind, strict=False) or "").lower()


def provisional_file_name(requested: str | None, url: str) -> str:
    """The name shown before the server answers: the requested one, else the URL's."""
    return requested or file_name_from_url(url) or DEFAULT_FILE_STEM


def choose_file_name(
    *,
    requested: str | None,
    disposition: str | None,
    url: str,
    content_type: str | None,
    allowed_extensions: frozenset[str],
) -> str:
    """The name the download is saved under.

    A requested name wins and must already carry a supported extension. Else
    the server's ``Content-Disposition`` name, else the URL path's last
    segment, else ``download``; such a name without a supported extension
    gets the one its ``Content-Type`` stands for (``report.php`` served as
    HTML becomes ``report.php.html``).
    """
    if requested is not None:
        suffix = name_suffix(requested)
        if suffix not in allowed_extensions:
            raise UrlDownloadUnsupportedTypeError(suffix)
        return requested
    name = file_name_from_disposition(disposition) or file_name_from_url(url) or DEFAULT_FILE_STEM
    if name_suffix(name) in allowed_extensions:
        return name
    typed = extension_for_type(content_type)
    if typed not in allowed_extensions:
        raise UrlDownloadUnsupportedTypeError(name_suffix(name) or typed)
    stem = name[: FILE_NAME_MAX_CHARS - len(typed)]
    return f"{stem}{typed}"


def target_path(folder: str, name: str) -> str:
    """The file path for ``name`` in ``folder``."""
    raw = f"{folder.rstrip('/')}/{name}"
    try:
        return normalize_file_path(raw)
    except InvalidPathValueError as exc:
        raise InvalidPathError(str(exc)) from exc


def progress_pct(bytes_done: int, bytes_total: int | None) -> int | None:
    """Whole percent done, or ``None`` while the size is unknown."""
    if bytes_total is None:
        return None
    if bytes_total <= 0:
        return 100
    return max(0, min(100, bytes_done * 100 // bytes_total))


def ingest_view(progress: IngestProgress) -> UrlDownloadIngestSchema:
    """Map an ingest job's durable counters to the card's stage and counts.

    Parsing and chunking are one ``chunking`` stage. Contextual retrieval
    reports under the job's ``chunking`` status, so it is told apart by its own
    counter; a job that reached embedding without ever reporting it skipped it.
    """
    status = progress.status
    contextualized = progress.chunks_contextualized
    stage: UrlDownloadIngestStage
    if status == "queued":
        stage = "queued"
    elif status in ("parsing", "chunking"):
        stage = "chunking" if contextualized is None else "contextualizing"
    elif status == "embedding":
        stage = "embedding"
    elif status == "summarizing":
        stage = "finishing"
    elif status == "ready":
        stage = "done"
    else:
        stage = "failed"
    return UrlDownloadIngestSchema(
        stage=stage,
        chunks_total=progress.chunks_total,
        contextualized=contextualized,
        embedded=progress.chunks_embedded,
        context_skipped=contextualized is None and status in ("embedding", "summarizing", "ready"),
    )


def is_downgrade(from_url: str, to_url: str) -> bool:
    """Whether a redirect would leave https for plain http."""
    return urlsplit(from_url).scheme == "https" and urlsplit(to_url).scheme == "http"


__all__ = [
    "DEFAULT_DOWNLOAD_FOLDER",
    "DEFAULT_FILE_STEM",
    "URL_MAX_CHARS",
    "choose_file_name",
    "clean_file_name",
    "extension_for_type",
    "file_name_from_disposition",
    "file_name_from_url",
    "is_downgrade",
    "log_url",
    "media_type",
    "name_suffix",
    "normalize_folder",
    "progress_pct",
    "provisional_file_name",
    "target_path",
    "url_host",
    "validate_download_url",
]
