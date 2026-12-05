// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";

import { ApiError } from "../../apis/fetch-client";
import { ViewerResourceError } from "../viewer/component/viewer-utils";
import { isCleanedUpVersion } from "./cleaned-up";

describe("cleaned-up file versions", () => {
  test("only the cleanup's own error code reads as cleaned up", () => {
    expect(
      isCleanedUpVersion(new ApiError(404, "file_version_cleaned_up", "gone", null)),
    ).toBe(true);
    expect(
      isCleanedUpVersion(new ViewerResourceError(404, "file_version_cleaned_up", "gone")),
    ).toBe(true);
  });

  test("a plain not-found or any other error keeps the ordinary text", () => {
    expect(isCleanedUpVersion(new ApiError(404, "file_not_found", "gone", null))).toBe(false);
    expect(isCleanedUpVersion(new ViewerResourceError(404, "file_not_found", "gone"))).toBe(false);
    expect(isCleanedUpVersion(new ApiError(500, "internal", "boom", null))).toBe(false);
    expect(isCleanedUpVersion(null)).toBe(false);
  });
});
