// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";

import { fileRefText } from "./file-ref";

describe("fileRefText", () => {
  test("names a file the way the librarian's listings do", () => {
    expect(fileRefText(102)).toBe("file:102");
  });
});
