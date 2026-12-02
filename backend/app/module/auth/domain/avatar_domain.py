"""Pure rules for account avatars: limits, object keys, versions, visibility."""

AVATAR_MAX_UPLOAD_BYTES = 10 * 1024 * 1024
AVATAR_MAX_SOURCE_PIXELS = 40_000_000
AVATAR_EDGE = 256
AVATAR_FALLBACK_EDGE = 192
AVATAR_TARGET_BYTES = 24 * 1024
AVATAR_HARD_LIMIT_BYTES = 64 * 1024
AVATAR_QUALITY_STEPS = (80, 70, 60, 50)
AVATAR_MIME_TYPE = "image/webp"
AVATAR_VERSION_LENGTH = 16
# Formats decoded from the bytes themselves; the extension and the client's
# content type are never trusted. HEIC is not decoded by this stack.
AVATAR_ACCEPTED_FORMATS = frozenset({"PNG", "JPEG", "WEBP", "GIF", "AVIF"})


def avatar_storage_key(user_id: int, token: str) -> str:
    """Return the owner-prefixed, non-guessable object key for one avatar."""
    return f"users/{user_id}/avatars/{token}.webp"


def avatar_version(sha256: str | None) -> str | None:
    """Return the short cache-busting version for a stored avatar, if any."""
    return None if sha256 is None else sha256[:AVATAR_VERSION_LENGTH]


def can_view_avatar(*, viewer_id: int, viewer_role: str, target_id: int) -> bool:
    """An account sees its own avatar; root sees every avatar in account management.

    No other account sees it: avatars are identity, not archive content, but
    the product does not yet render another normal account's face anywhere,
    so the grant stays as narrow as the surfaces that use it.
    """
    return viewer_id == target_id or viewer_role == "root"


__all__ = [
    "AVATAR_ACCEPTED_FORMATS",
    "AVATAR_EDGE",
    "AVATAR_FALLBACK_EDGE",
    "AVATAR_HARD_LIMIT_BYTES",
    "AVATAR_MAX_SOURCE_PIXELS",
    "AVATAR_MAX_UPLOAD_BYTES",
    "AVATAR_MIME_TYPE",
    "AVATAR_QUALITY_STEPS",
    "AVATAR_TARGET_BYTES",
    "avatar_storage_key",
    "avatar_version",
    "can_view_avatar",
]
