"""Account avatars: validation, WebP re-encoding, storage lifecycle, visibility."""

import asyncio
from collections.abc import AsyncIterator, Callable
from datetime import datetime
from io import BytesIO
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import Engine, text

from app.infrastructure.files.storage_errors import StorageUnavailableError
from app.module.auth.domain.avatar_domain import (
    AVATAR_EDGE,
    AVATAR_HARD_LIMIT_BYTES,
    AVATAR_MAX_UPLOAD_BYTES,
    avatar_storage_key,
    can_view_avatar,
)
from app.module.auth.exception.domain_error import (
    AvatarNotFoundError,
    AvatarStorageError,
    AvatarTooLargeError,
    AvatarUnsupportedError,
)
from app.module.auth.model.auth_model import AppUserModel
from app.module.auth.service.avatar_image import encode_avatar
from app.module.auth.service.avatar_service import AvatarService
from app.shared.byte_stream import ByteStream, SavedObject
from tests.conftest import UserClient

UPLOAD = "/api/v1/auth/profile/avatar"


def _image(
    fmt: str,
    width: int = 640,
    height: int = 360,
    *,
    mode: str = "RGB",
    **save: Any,
) -> bytes:
    color: tuple[int, ...] = (200, 40, 90, 120) if mode == "RGBA" else (20, 120, 200)
    image = Image.new(mode, (width, height), color)
    # A contrasting block keeps the encoder honest about cropping.
    image.paste((250, 250, 250) if mode == "RGB" else (250, 250, 250, 255), (0, 0, 40, 40))
    output = BytesIO()
    image.save(output, format=fmt, **save)
    return output.getvalue()


def _jpeg_with_exif() -> bytes:
    exif = Image.Exif()
    exif[0x0112] = 6  # Orientation: rotate 90 degrees clockwise.
    exif[0x010F] = "SecretCamera"
    return _image("JPEG", 600, 300, exif=exif.tobytes())


def _animated_gif() -> bytes:
    frames = [Image.new("P", (120, 80), index) for index in (10, 200)]
    output = BytesIO()
    frames[0].save(output, format="GIF", save_all=True, append_images=frames[1:], duration=50)
    return output.getvalue()


def _upload(client: TestClient, data: bytes, name: str = "me.png", ctype: str = "image/png") -> Any:
    return client.put(UPLOAD, files={"file": (name, data, ctype)})


# --- encoder -----------------------------------------------------------------


@pytest.mark.parametrize(
    "data",
    [
        _image("PNG"),
        _image("PNG", mode="RGBA"),
        _image("JPEG"),
        _image("WEBP"),
        _animated_gif(),
    ],
    ids=["png", "png-alpha", "jpeg", "webp", "gif-animated"],
)
def test_encoder_returns_small_square_webp(data: bytes) -> None:
    encoded = encode_avatar(data)
    decoded = Image.open(BytesIO(encoded.data))
    assert decoded.format == "WEBP"
    assert decoded.size == (encoded.edge, encoded.edge)
    assert encoded.edge == AVATAR_EDGE
    assert len(encoded.data) <= AVATAR_HARD_LIMIT_BYTES
    assert getattr(decoded, "n_frames", 1) == 1


def test_encoder_applies_orientation_and_strips_metadata() -> None:
    encoded = encode_avatar(_jpeg_with_exif())
    decoded = Image.open(BytesIO(encoded.data))
    assert decoded.size == (AVATAR_EDGE, AVATAR_EDGE)
    assert not decoded.info.get("exif")
    assert not decoded.info.get("icc_profile")
    assert not decoded.info.get("xmp")
    assert b"SecretCamera" not in encoded.data


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"not an image at all",
        b"%PDF-1.7\n1 0 obj\n<<>>\nendobj\n",
        _image("BMP"),
        _image("PNG")[:64],
    ],
    ids=["empty", "text", "pdf", "bmp", "truncated"],
)
def test_encoder_rejects_non_images_by_content(data: bytes) -> None:
    with pytest.raises(AvatarUnsupportedError):
        encode_avatar(data)


def test_visibility_rule_is_owner_or_root() -> None:
    assert can_view_avatar(viewer_id=3, viewer_role="user", target_id=3)
    assert can_view_avatar(viewer_id=1, viewer_role="root", target_id=3)
    assert not can_view_avatar(viewer_id=4, viewer_role="user", target_id=3)


# --- service with fake storage ----------------------------------------------


class FakeStorage:
    """In-memory storage router stand-in that records puts and deletes."""

    def __init__(self, *, backend: str = "r2", fail_save: bool = False) -> None:
        self.default_backend = backend
        self.objects: dict[tuple[str, str], bytes] = {}
        self.deleted: list[tuple[str, str | None]] = []
        self.fail_save = fail_save

    async def save_stream(
        self,
        key: str,
        chunks: AsyncIterator[bytes],
        *,
        backend: str | None = None,
    ) -> SavedObject:
        data = b"".join([chunk async for chunk in chunks])
        if self.fail_save:
            raise StorageUnavailableError()
        self.objects[(backend or self.default_backend, key)] = data
        return SavedObject(key=key, size=len(data), sha256="0" * 64)

    async def open_stream(
        self,
        key: str,
        *,
        backend: str | None = None,
        start: int | None = None,
        end: int | None = None,
    ) -> ByteStream:  # pragma: no cover - not used by these unit tests
        raise NotImplementedError

    async def delete(self, key: str, *, backend: str | None = None) -> None:
        self.deleted.append((key, backend))
        self.objects.pop((backend or self.default_backend, key), None)


class FakeRepository:
    def __init__(self, user: AppUserModel) -> None:
        self.user = user

    async def get_by_id(self, user_id: int) -> AppUserModel | None:
        return self.user if user_id == self.user.id else None

    async def lock_by_id(self, user_id: int) -> AppUserModel | None:
        return await self.get_by_id(user_id)

    async def update_avatar(
        self,
        user: AppUserModel,
        *,
        storage_backend: str | None,
        storage_key: str | None,
        sha256: str | None,
        now: datetime,
    ) -> AppUserModel:
        user.avatar_storage_backend = storage_backend
        user.avatar_storage_key = storage_key
        user.avatar_sha256 = sha256
        user.avatar_updated_at = None if storage_key is None else now
        return user


async def _chunks(data: bytes) -> AsyncIterator[bytes]:
    yield data


def _service(storage: FakeStorage, *, viewer_id: int = 7, role: str = "user") -> AvatarService:
    user = AppUserModel(id=7, username="member", password_hash="x", role="user")
    return AvatarService(
        repository=FakeRepository(user),
        storage=storage,
        viewer_id=viewer_id,
        viewer_role=role,
    )


def test_service_puts_to_configured_bucket_and_deletes_replaced_object() -> None:
    storage = FakeStorage(backend="r2")
    service = _service(storage)

    first = asyncio.run(service.upload(_chunks(_image("PNG"))))
    assert first.avatar_version is not None
    [(backend, first_key)] = list(storage.objects)
    assert backend == "r2"
    assert first_key.startswith("users/7/avatars/") and first_key.endswith(".webp")
    assert len(first_key.removeprefix("users/7/avatars/").removesuffix(".webp")) == 32
    assert Image.open(BytesIO(storage.objects[(backend, first_key)])).format == "WEBP"

    second = asyncio.run(service.upload(_chunks(_image("PNG", 300, 900, mode="RGBA"))))
    assert second.avatar_version != first.avatar_version
    assert storage.deleted == [(first_key, "r2")]
    [(_, second_key)] = list(storage.objects)
    assert second_key != first_key

    asyncio.run(service.remove())
    assert storage.deleted[-1] == (second_key, "r2")
    assert storage.objects == {}
    # Removing again is a no-op.
    asyncio.run(service.remove())
    assert len(storage.deleted) == 2


def test_service_rejects_before_touching_storage() -> None:
    storage = FakeStorage()
    service = _service(storage)
    with pytest.raises(AvatarUnsupportedError):
        asyncio.run(service.upload(_chunks(b"GIF89a-but-not-really")))
    with pytest.raises(AvatarTooLargeError):
        asyncio.run(service.upload(_chunks(b"\0" * (AVATAR_MAX_UPLOAD_BYTES + 1))))
    assert storage.objects == {}
    assert storage.deleted == []


def test_service_storage_failure_keeps_row_unchanged() -> None:
    storage = FakeStorage(fail_save=True)
    service = _service(storage)
    with pytest.raises(AvatarStorageError):
        asyncio.run(service.upload(_chunks(_image("PNG"))))
    with pytest.raises(AvatarNotFoundError):
        asyncio.run(service.meta(7))


def test_key_layout_is_owner_prefixed() -> None:
    assert avatar_storage_key(12, "ab" * 16) == f"users/12/avatars/{'ab' * 16}.webp"


# --- API ----------------------------------------------------------------------


def _stored_row(engine: Engine, user_id: int) -> dict[str, Any]:
    with engine.connect() as connection:
        row = connection.execute(
            text(
                "SELECT avatar_storage_backend, avatar_storage_key, avatar_sha256, "
                "avatar_updated_at FROM app_user WHERE id = :id"
            ),
            {"id": user_id},
        ).mappings()
        return dict(row.one())


def test_avatar_api_upload_serve_replace_remove(
    user_client_factory: Callable[..., UserClient],
    owner_engine: Engine,
    settings: Any,
) -> None:
    member = user_client_factory()
    client = member.client
    data_dir = Path(settings.data_dir)

    assert client.get("/api/v1/auth/me").json()["avatar_version"] is None
    assert client.get(f"/api/v1/users/{member.user_id}/avatar").status_code == 404

    uploaded = _upload(client, _jpeg_with_exif(), "photo.jpg", "image/jpeg")
    assert uploaded.status_code == 200, uploaded.text
    version = uploaded.json()["avatar_version"]
    assert isinstance(version, str) and len(version) == 16
    assert client.get("/api/v1/auth/status").json()["user"]["avatar_version"] == version

    row = _stored_row(owner_engine, member.user_id)
    assert row["avatar_storage_backend"] == "local"
    assert row["avatar_storage_key"].startswith(f"users/{member.user_id}/avatars/")
    first_path = data_dir / row["avatar_storage_key"]
    assert first_path.is_file()

    image = client.get(f"/api/v1/users/{member.user_id}/avatar", params={"v": version})
    assert image.status_code == 200
    assert image.headers["content-type"] == "image/webp"
    assert image.headers["cache-control"] == "private, max-age=31536000, immutable"
    assert image.headers["x-content-type-options"] == "nosniff"
    assert "sandbox" in image.headers["content-security-policy"]
    decoded = Image.open(BytesIO(image.content))
    assert decoded.format == "WEBP"
    assert decoded.size == (AVATAR_EDGE, AVATAR_EDGE)
    assert b"SecretCamera" not in image.content

    unversioned = client.get(f"/api/v1/users/{member.user_id}/avatar")
    assert unversioned.headers["cache-control"] == "private, no-cache"
    cached = client.get(
        f"/api/v1/users/{member.user_id}/avatar",
        headers={"If-None-Match": image.headers["etag"]},
    )
    assert cached.status_code == 304

    replaced = _upload(client, _image("PNG", mode="RGBA"))
    assert replaced.status_code == 200, replaced.text
    assert replaced.json()["avatar_version"] != version
    assert not first_path.exists()
    second_path = data_dir / _stored_row(owner_engine, member.user_id)["avatar_storage_key"]
    assert second_path.is_file()

    removed = client.delete(UPLOAD)
    assert removed.status_code == 204
    assert not second_path.exists()
    assert _stored_row(owner_engine, member.user_id) == {
        "avatar_storage_backend": None,
        "avatar_storage_key": None,
        "avatar_sha256": None,
        "avatar_updated_at": None,
    }
    assert client.get(f"/api/v1/users/{member.user_id}/avatar").status_code == 404
    assert client.delete(UPLOAD).status_code == 204


def test_avatar_api_rejects_non_images_and_oversize(
    user_client_factory: Callable[..., UserClient],
    owner_engine: Engine,
) -> None:
    member = user_client_factory()
    # A PNG file name and content type do not make text an image.
    fake = _upload(member.client, b"hello, not a picture", "trick.png", "image/png")
    assert fake.status_code == 422
    assert fake.json()["error"] == "avatar_unsupported"

    oversize = _upload(member.client, b"\0" * (AVATAR_MAX_UPLOAD_BYTES + 1))
    assert oversize.status_code == 413
    assert oversize.json()["error"] == "avatar_too_large"

    assert _stored_row(owner_engine, member.user_id)["avatar_storage_key"] is None


def test_avatar_visibility_owner_and_root_only(
    root_account: UserClient,
    user_client_factory: Callable[..., UserClient],
) -> None:
    alice = user_client_factory("alice")
    bob = user_client_factory("bob")
    assert _upload(alice.client, _image("PNG")).status_code == 200
    url = f"/api/v1/users/{alice.user_id}/avatar"

    assert alice.client.get(url).status_code == 200
    root_view = root_account.client.get(url)
    assert root_view.status_code == 200
    assert root_view.headers["content-type"] == "image/webp"

    hidden = bob.client.get(url)
    assert hidden.status_code == 404
    assert hidden.json()["error"] == "avatar_not_found"
    assert bob.client.get(f"/api/v1/users/{alice.user_id + 999}/avatar").status_code == 404

    # Root's account list carries the version so the card can show the image.
    accounts = root_account.client.get("/api/v1/accounts").json()["items"]
    versions = {item["user_id"]: item["avatar_version"] for item in accounts}
    assert versions[alice.user_id] is not None
    assert versions[bob.user_id] is None


def test_avatar_routes_require_a_session(client: TestClient) -> None:
    client.post("/api/v1/auth/logout")
    assert _upload(client, _image("PNG")).status_code == 401
    assert client.delete(UPLOAD).status_code == 401
    assert client.get("/api/v1/users/1/avatar").status_code == 401
