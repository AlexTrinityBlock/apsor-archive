/** Mirrors the backend's `AVATAR_MAX_UPLOAD_BYTES` so an oversized pick fails fast. */
export const AVATAR_MAX_UPLOAD_BYTES = 10 * 1024 * 1024;

/**
 * File-picker hint only; the server identifies the format from the bytes and
 * rejects anything that does not decode.
 */
export const AVATAR_ACCEPT = "image/png,image/jpeg,image/webp,image/gif,image/avif";

/** True when a picked file exceeds the server's upload cap. */
export function isAvatarTooLarge(size: number): boolean {
  return size > AVATAR_MAX_UPLOAD_BYTES;
}
