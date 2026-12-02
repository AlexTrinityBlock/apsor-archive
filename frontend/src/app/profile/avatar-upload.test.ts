// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";

import { AVATAR_ACCEPT, AVATAR_MAX_UPLOAD_BYTES, isAvatarTooLarge } from "./avatar-upload";

describe("avatar upload guard", () => {
  test("the client size check matches the 10 MiB server cap", () => {
    expect(AVATAR_MAX_UPLOAD_BYTES).toBe(10 * 1024 * 1024);
    expect(isAvatarTooLarge(AVATAR_MAX_UPLOAD_BYTES)).toBe(false);
    expect(isAvatarTooLarge(AVATAR_MAX_UPLOAD_BYTES + 1)).toBe(true);
  });

  test("the picker offers only the formats the server decodes", () => {
    expect(AVATAR_ACCEPT.split(",")).toEqual([
      "image/png",
      "image/jpeg",
      "image/webp",
      "image/gif",
      "image/avif",
    ]);
  });
});
