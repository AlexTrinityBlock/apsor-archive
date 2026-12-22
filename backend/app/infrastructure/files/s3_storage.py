"""S3-compatible object-storage adapter (RustFS, Cloudflare R2, AWS S3, ...).

The same adapter serves every S3-compatible provider. Provider differences are
configuration only: the endpoint URL, region, and addressing style. RustFS and
most self-hosted servers need path-style addressing; R2 accepts both.

One boto3 client is created lazily per process and shared by every request.
The synchronous client is safe for concurrent calls, and each call runs in a
worker thread so the event loop is never blocked. The constructor performs no
network I/O or client creation, which keeps startup and configuration checks
offline.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import threading
from collections.abc import AsyncIterator, Callable
from typing import Any, Final, Literal

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError
from pydantic import SecretStr

from app.infrastructure.files.storage_errors import (
    StorageConfigurationError,
    StorageObjectMissingError,
    StorageRangeNotSatisfiableError,
    StorageUnavailableError,
)
from app.shared.byte_stream import (
    STREAM_CHUNK_BYTES,
    ByteStream,
    SavedObject,
    StreamHasher,
    iterate_bytes,
)

logger = logging.getLogger(__name__)

# S3 requires every multipart part except the last to be at least 5 MiB. 8 MiB
# keeps an upload at the default 100 MiB limit to thirteen parts while bounding
# the bytes buffered per in-flight upload to about one part.
MULTIPART_PART_BYTES: Final[int] = 8 * 1024 * 1024
_CONTENT_RANGE = re.compile(r"^bytes (\d+)-(\d+)/(\d+)$")
_UNSATISFIED_RANGE = re.compile(r"^bytes \*/(\d+)$")
_MISSING_ERROR_CODES: Final[frozenset[str]] = frozenset({"NoSuchKey", "NotFound", "404"})
_CLIENT_CACHE: dict[tuple[str, str, str, str, str], Any] = {}
_CLIENT_LOCK = threading.Lock()

AddressingStyle = Literal["path", "virtual"]
ClientFactory = Callable[..., Any]


class S3ObjectStorage:
    """Persist original bytes in one private S3-compatible bucket.

    ``label`` only shapes configuration error messages (for example ``R2`` or
    ``S3``); it never appears in API responses for runtime failures.
    ``create_bucket_if_missing`` lets a self-hosted store such as the bundled
    RustFS service start empty: the first write that meets ``NoSuchBucket``
    creates the bucket once and retries. Leave it off for managed providers,
    where the bucket is provisioned out of band.
    """

    def __init__(
        self,
        *,
        endpoint_url: str,
        bucket: str,
        access_key_id: SecretStr,
        secret_access_key: SecretStr,
        region: str = "auto",
        prefix: str = "",
        addressing_style: AddressingStyle = "path",
        create_bucket_if_missing: bool = False,
        label: str = "S3",
        client_factory: ClientFactory | None = None,
        part_bytes: int = MULTIPART_PART_BYTES,
        chunk_bytes: int = STREAM_CHUNK_BYTES,
    ) -> None:
        endpoint = endpoint_url.strip().rstrip("/")
        resolved_bucket = bucket.strip()
        if not endpoint or not resolved_bucket:
            raise StorageConfigurationError(
                f"The {label} endpoint URL and bucket name are required."
            )
        if not endpoint.startswith(("https://", "http://")):
            raise StorageConfigurationError(f"The {label} endpoint URL must be an HTTP(S) URL.")
        if not access_key_id.get_secret_value().strip():
            raise StorageConfigurationError(f"The {label} access key ID is required.")
        if not secret_access_key.get_secret_value().strip():
            raise StorageConfigurationError(f"The {label} secret access key is required.")
        if addressing_style not in ("path", "virtual"):
            raise StorageConfigurationError(
                f"The {label} addressing style must be 'path' or 'virtual'."
            )

        self._endpoint_url = endpoint
        self._bucket = resolved_bucket
        self._region = region.strip() or "auto"
        self._access_key_id = access_key_id
        self._secret_access_key = secret_access_key
        self._prefix = prefix.strip().strip("/")
        self._addressing_style: AddressingStyle = addressing_style
        self._create_bucket_if_missing = create_bucket_if_missing
        self._client_factory = client_factory
        self._bucket_lock = threading.Lock()
        self._bucket_ready = False
        # Production keeps the default part size, which is above the 5 MiB S3
        # minimum; tests inject a smaller size together with a fake client.
        if part_bytes <= 0 or chunk_bytes <= 0:
            raise StorageConfigurationError(f"The {label} part and chunk sizes must be positive.")
        self._part_bytes = part_bytes
        self._chunk_bytes = chunk_bytes

    def _object_key(self, key: str) -> str:
        """Map an opaque database key to the bucket object key."""
        candidate = key.strip()
        if not candidate or candidate.startswith("/"):
            raise ValueError("Storage key must be a non-empty relative path.")
        if any(part in {".", ".."} for part in candidate.split("/")):
            raise ValueError("Storage key must not contain relative path segments.")
        if self._prefix:
            return f"{self._prefix}/{candidate}"
        return candidate

    def _client(self) -> Any:
        """Return the process-wide client, creating it on first use."""
        access_key_id = self._access_key_id.get_secret_value()
        secret_access_key = self._secret_access_key.get_secret_value()
        # Fingerprint the secret so a rotated credential causes a fresh client
        # without keeping the plaintext in the cache key.
        secret_fingerprint = hashlib.sha256(secret_access_key.encode("utf-8")).hexdigest()
        cache_key = (
            self._endpoint_url,
            access_key_id,
            secret_fingerprint,
            self._region,
            self._addressing_style,
        )
        factory = self._client_factory or boto3.client
        with _CLIENT_LOCK:
            client = _CLIENT_CACHE.get(cache_key)
            if client is None:
                client = factory(
                    "s3",
                    endpoint_url=self._endpoint_url,
                    aws_access_key_id=access_key_id,
                    aws_secret_access_key=secret_access_key,
                    region_name=self._region,
                    config=Config(
                        signature_version="s3v4",
                        retries={"max_attempts": 5, "mode": "standard"},
                        connect_timeout=10,
                        read_timeout=60,
                        s3={"addressing_style": self._addressing_style},
                    ),
                )
                _CLIENT_CACHE[cache_key] = client
            return client

    async def save(self, key: str, data: bytes) -> str:
        """Upload bytes and return the database storage key.

        A buffer smaller than one part is a single ``put_object``; a larger one
        goes through the same multipart path as a streamed upload.
        """
        saved = await self.save_stream(key, iterate_bytes(data, self._chunk_bytes))
        return saved.key

    async def save_stream(self, key: str, chunks: AsyncIterator[bytes]) -> SavedObject:
        """Upload a chunk stream with S3 multipart upload.

        Chunks are buffered until one part is full; only then is a multipart
        upload created and the part sent. A stream that ends before the first
        part fills is written with a single ``put_object``. Any failure or
        cancellation after the multipart upload exists aborts it, so no
        orphaned parts remain. Exceptions raised by the source stream itself
        (for example a size-limit error) propagate unchanged after the abort.
        """
        object_key = self._object_key(key)
        hasher = StreamHasher()
        buffer = bytearray()
        upload_id: str | None = None
        parts: list[dict[str, Any]] = []
        client: Any = None
        try:
            client = self._client()
            async for chunk in chunks:
                if not chunk:
                    continue
                hasher.update(chunk)
                buffer.extend(chunk)
                while len(buffer) >= self._part_bytes:
                    if upload_id is None:
                        upload_id = await asyncio.to_thread(
                            self._create_multipart, client, object_key
                        )
                    # Hand the filled buffer itself to boto (no 8 MiB copy) and
                    # carry only the overflow, at most one chunk, forward.
                    body = buffer
                    buffer = body[self._part_bytes :]
                    del body[self._part_bytes :]
                    parts.append(
                        await asyncio.to_thread(
                            self._upload_part, client, object_key, upload_id, len(parts) + 1, body
                        )
                    )
                    del body
            if upload_id is None:
                await asyncio.to_thread(self._put_object, client, object_key, buffer)
            else:
                if buffer:
                    parts.append(
                        await asyncio.to_thread(
                            self._upload_part,
                            client,
                            object_key,
                            upload_id,
                            len(parts) + 1,
                            buffer,
                        )
                    )
                await asyncio.to_thread(
                    client.complete_multipart_upload,
                    Bucket=self._bucket,
                    Key=object_key,
                    UploadId=upload_id,
                    MultipartUpload={"Parts": parts},
                )
        except BaseException as exc:
            # BaseException: a cancelled request (client disconnect) must abort too.
            if upload_id is not None:
                await self._abort_multipart(client, object_key, upload_id)
            if isinstance(exc, ClientError):
                raise _translate_client_error(exc) from None
            if isinstance(exc, BotoCoreError):
                raise StorageUnavailableError() from None
            raise
        return hasher.result(key)

    async def size(self, key: str) -> int:
        """Return the stored size; a missing object is a domain-safe error."""
        size = await self.head_size(key)
        if size is None:
            raise StorageObjectMissingError()
        return size

    async def open_stream(
        self,
        key: str,
        *,
        start: int | None = None,
        end: int | None = None,
    ) -> ByteStream:
        """Open one object (or an inclusive byte range) as a lazy chunk stream.

        ``get_object`` runs now, so a missing key or an unavailable backend
        fails before the caller commits to a response. A range uses the native
        ``Range`` header; the body is then read ``chunk_bytes`` at a time in a
        worker thread and closed when the stream ends or is closed.
        """
        object_key = self._object_key(key)
        range_header: str | None = None
        if start is not None or end is not None:
            first = 0 if start is None else start
            if first < 0 or (end is not None and end < first):
                raise StorageRangeNotSatisfiableError()
            range_header = f"bytes={first}-" if end is None else f"bytes={first}-{end}"
        try:
            client = self._client()
            response = await asyncio.to_thread(self._get_object, client, object_key, range_header)
        except ClientError as exc:
            raise _translate_client_error(exc) from None
        except BotoCoreError:
            raise StorageUnavailableError() from None
        body = response["Body"]
        length = int(response.get("ContentLength", 0))
        content_range = _CONTENT_RANGE.fullmatch(str(response.get("ContentRange") or ""))
        if content_range is not None:
            first_byte, last_byte, total = (int(value) for value in content_range.groups())
        else:
            first_byte, last_byte, total = 0, length - 1, length
        return ByteStream(
            self._body_chunks(body),
            total_size=total,
            start=first_byte,
            end=last_byte,
        )

    async def _body_chunks(self, body: Any) -> AsyncIterator[bytes]:
        try:
            while True:
                try:
                    chunk = await asyncio.to_thread(body.read, self._chunk_bytes)
                except ClientError as exc:
                    raise _translate_client_error(exc) from None
                except (BotoCoreError, OSError):
                    raise StorageUnavailableError() from None
                if not chunk:
                    return
                yield chunk
        finally:
            body.close()

    async def read(self, key: str) -> bytes:
        """Download one object; missing keys become a domain-safe error."""
        object_key = self._object_key(key)
        try:
            client = self._client()
            return await asyncio.to_thread(self._read_object, client, object_key)
        except ClientError as exc:
            raise _translate_client_error(exc) from None
        except BotoCoreError:
            raise StorageUnavailableError() from None

    async def delete(self, key: str) -> None:
        """Delete one object. S3 delete is idempotent for a missing key."""
        object_key = self._object_key(key)
        try:
            client = self._client()
            await asyncio.to_thread(
                client.delete_object,
                Bucket=self._bucket,
                Key=object_key,
            )
        except ClientError as exc:
            raise _translate_client_error(exc) from None
        except BotoCoreError:
            raise StorageUnavailableError() from None

    async def head_size(self, key: str) -> int | None:
        """Return the remote size, or ``None`` when the object is absent.

        The migration script uses this for an idempotent existence check before
        deciding whether an object needs to be uploaded again.
        """
        object_key = self._object_key(key)
        try:
            client = self._client()
            size = await asyncio.to_thread(self._head_object, client, object_key)
        except ClientError as exc:
            raise _translate_client_error(exc) from None
        except BotoCoreError:
            raise StorageUnavailableError() from None
        return size

    def _with_bucket(self, client: Any, call: Callable[[], Any]) -> Any:
        """Run one write; create a missing bucket once when that is enabled."""
        try:
            return call()
        except ClientError as exc:
            if not (self._create_bucket_if_missing and _is_missing_bucket(exc)):
                raise
            self._ensure_bucket(client)
            return call()

    def _put_object(self, client: Any, object_key: str, data: bytes | bytearray) -> None:
        self._with_bucket(
            client,
            lambda: client.put_object(Bucket=self._bucket, Key=object_key, Body=data),
        )

    def _create_multipart(self, client: Any, object_key: str) -> str:
        response = self._with_bucket(
            client,
            lambda: client.create_multipart_upload(Bucket=self._bucket, Key=object_key),
        )
        return str(response["UploadId"])

    def _upload_part(
        self,
        client: Any,
        object_key: str,
        upload_id: str,
        part_number: int,
        body: bytes | bytearray,
    ) -> dict[str, Any]:
        response = client.upload_part(
            Bucket=self._bucket,
            Key=object_key,
            UploadId=upload_id,
            PartNumber=part_number,
            Body=body,
        )
        return {"ETag": response["ETag"], "PartNumber": part_number}

    async def _abort_multipart(self, client: Any, object_key: str, upload_id: str) -> None:
        """Best-effort abort that never masks the failure that caused it."""
        try:
            await asyncio.to_thread(
                client.abort_multipart_upload,
                Bucket=self._bucket,
                Key=object_key,
                UploadId=upload_id,
            )
        except Exception as exc:
            logger.warning(
                "Could not abort an incomplete multipart upload (%s); a bucket "
                "lifecycle rule for incomplete multipart uploads reclaims it.",
                type(exc).__name__,
            )

    def _get_object(self, client: Any, object_key: str, range_header: str | None) -> Any:
        if range_header is None:
            return client.get_object(Bucket=self._bucket, Key=object_key)
        return client.get_object(Bucket=self._bucket, Key=object_key, Range=range_header)

    def _ensure_bucket(self, client: Any) -> None:
        """Create the bucket once; a concurrent creator is not an error."""
        with self._bucket_lock:
            if self._bucket_ready:
                return
            try:
                client.create_bucket(Bucket=self._bucket)
            except ClientError as exc:
                code = str(exc.response.get("Error", {}).get("Code", ""))
                if code not in {"BucketAlreadyOwnedByYou", "BucketAlreadyExists"}:
                    raise
            self._bucket_ready = True

    def _read_object(self, client: Any, object_key: str) -> bytes:
        response = client.get_object(Bucket=self._bucket, Key=object_key)
        body = response["Body"]
        try:
            return body.read()
        finally:
            body.close()

    def _head_object(self, client: Any, object_key: str) -> int | None:
        try:
            response = client.head_object(Bucket=self._bucket, Key=object_key)
        except ClientError as exc:
            if _is_missing_object(exc):
                return None
            raise
        return int(response.get("ContentLength", 0))


def _is_missing_bucket(exc: ClientError) -> bool:
    return str(exc.response.get("Error", {}).get("Code", "")) == "NoSuchBucket"


def _is_missing_object(exc: ClientError) -> bool:
    error = exc.response.get("Error", {})
    code = str(error.get("Code", ""))
    status = exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode")
    if code == "NoSuchBucket":
        # A missing bucket is a configuration/availability failure, not a
        # missing object. It must never make delete or upload look idempotent.
        return False
    return code in _MISSING_ERROR_CODES or status == 404


def _is_invalid_range(exc: ClientError) -> bool:
    code = str(exc.response.get("Error", {}).get("Code", ""))
    status = exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode")
    return code == "InvalidRange" or status == 416


def _unsatisfied_range_size(exc: ClientError) -> int | None:
    """Total object size reported with an ``InvalidRange`` error, if any.

    AWS puts it in the error body as ``ActualObjectSize``; R2 and other
    S3-compatible stores send ``Content-Range: bytes */size``. Only digits are
    accepted, so no provider text can reach a caller.
    """
    actual = str(exc.response.get("Error", {}).get("ActualObjectSize", "")).strip()
    if actual.isdigit():
        return int(actual)
    headers = exc.response.get("ResponseMetadata", {}).get("HTTPHeaders", {}) or {}
    content_range = str(headers.get("content-range") or headers.get("Content-Range") or "")
    match = _UNSATISFIED_RANGE.fullmatch(content_range.strip())
    return int(match.group(1)) if match is not None else None


def _translate_client_error(
    exc: ClientError,
) -> StorageObjectMissingError | StorageRangeNotSatisfiableError | StorageUnavailableError:
    """Map botocore errors without copying provider messages into the error."""
    if _is_missing_object(exc):
        return StorageObjectMissingError()
    if _is_invalid_range(exc):
        return StorageRangeNotSatisfiableError(_unsatisfied_range_size(exc))
    return StorageUnavailableError()
