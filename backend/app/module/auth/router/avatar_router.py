"""HTTP adapters for account avatars.

The signed-in account uploads or removes its own avatar under
``/auth/profile/avatar``. ``/users/{user_id}/avatar`` streams an avatar to its
owner and to root (account management); every other caller gets ``404``. The
bytes always come through the API, never from a bucket or presigned URL.
"""

from typing import Annotated

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    File,
    Query,
    Request,
    Response,
    UploadFile,
    status,
)
from fastapi.responses import StreamingResponse

from app.module.auth.avatar_dependencies import get_avatar_service
from app.module.auth.domain.avatar_domain import AVATAR_MAX_UPLOAD_BYTES
from app.module.auth.schema.auth_schema import UserAvatarSchema
from app.module.auth.service.avatar_service import AvatarService
from app.shared.byte_stream import STREAM_CHUNK_BYTES
from app.shared.spooled_file import bounded_chunks

router = APIRouter(tags=["auth"])

_IMMUTABLE_CACHE = "private, max-age=31536000, immutable"
_REVALIDATE_CACHE = "private, no-cache"
_IMAGE_HEADERS = {
    "Content-Security-Policy": "default-src 'none'; sandbox",
    "Cross-Origin-Resource-Policy": "same-origin",
    "X-Content-Type-Options": "nosniff",
    "Vary": "Cookie",
}

Service = Annotated[AvatarService, Depends(get_avatar_service)]


@router.put(
    "/auth/profile/avatar",
    response_model=UserAvatarSchema,
    operation_id="uploadUserAvatar",
)
async def upload_user_avatar(
    file: Annotated[UploadFile, File()],
    service: Service,
) -> UserAvatarSchema:
    """Replace the signed-in account's avatar.

    PNG, JPEG, WebP, GIF (first frame), and AVIF are identified from the bytes
    and re-encoded as a metadata-free, center-cropped 256 px square WebP. An
    upload over the limit is ``413 avatar_too_large``; anything that does not
    decode is ``422 avatar_unsupported``.
    """
    chunks = bounded_chunks(file.read, AVATAR_MAX_UPLOAD_BYTES, STREAM_CHUNK_BYTES)
    return await service.upload(chunks)


@router.delete(
    "/auth/profile/avatar",
    status_code=status.HTTP_204_NO_CONTENT,
    operation_id="deleteUserAvatar",
)
async def delete_user_avatar(service: Service) -> Response:
    """Remove the signed-in account's avatar; the UI falls back to initials."""
    await service.remove()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get(
    "/users/{user_id}/avatar",
    response_class=Response,
    responses={
        200: {
            "description": "The account's avatar as a square WebP.",
            "content": {"image/webp": {"schema": {"type": "string", "format": "binary"}}},
        },
        304: {"description": "The cached avatar is still current."},
    },
    operation_id="getUserAvatar",
)
async def get_user_avatar(
    user_id: int,
    request: Request,
    service: Service,
    v: Annotated[str | None, Query(max_length=64)] = None,
) -> Response:
    """Stream an avatar to its owner or root with a strong ETag.

    A request whose ``v`` matches the current version may be cached for a
    year, because a new avatar always has a new version; any other request
    revalidates. Missing and hidden avatars are both ``404 avatar_not_found``.
    """
    meta = await service.meta(user_id)
    etag = f'"{meta.etag}"'
    headers = {
        **_IMAGE_HEADERS,
        "ETag": etag,
        "Cache-Control": _IMMUTABLE_CACHE if v == meta.version else _REVALIDATE_CACHE,
    }
    if _etag_matches(request.headers.get("if-none-match"), etag):
        return Response(status_code=status.HTTP_304_NOT_MODIFIED, headers=headers)
    image = await service.image(user_id)
    cleanup = BackgroundTasks()
    cleanup.add_task(image.stream.aclose)
    return StreamingResponse(
        image.stream,
        media_type=image.meta.mime_type,
        headers={**headers, "Content-Length": str(image.stream.content_length)},
        background=cleanup,
    )


def _etag_matches(header: str | None, etag: str) -> bool:
    if not header:
        return False
    candidates = {item.strip().removeprefix("W/") for item in header.split(",")}
    return "*" in candidates or etag in candidates


__all__ = ["router"]
