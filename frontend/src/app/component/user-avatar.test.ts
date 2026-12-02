// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";

import { avatarSource } from "./user-avatar";

describe("avatar source", () => {
  test("no version means initials, not a request", () => {
    expect(avatarSource(4, null)).toBeNull();
    expect(avatarSource(4, undefined)).toBeNull();
    expect(avatarSource(4, "")).toBeNull();
    expect(avatarSource(null, "abc")).toBeNull();
  });

  test("a version becomes a same-origin cache-busting URL", () => {
    expect(avatarSource(4, "0123456789abcdef")).toBe(
      "/api/v1/users/4/avatar?v=0123456789abcdef",
    );
  });
});
