// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";

import { errorCodeKey } from "./errors";
import { translate } from "./translate";

describe("library change error codes", () => {
  const codes = ["move_busy", "ingest_target_changed", "approval_stale", "file_move_refused"];

  test("each code has localized copy in every locale", () => {
    for (const code of codes) {
      const key = errorCodeKey(code);
      if (key === null) {
        throw new Error(`no copy for ${code}`);
      }
      expect(String(key)).toBe(`core.errors.${code}`);
      for (const locale of ["en", "zh-TW", "zh-CN"] as const) {
        const text = translate(locale, key);
        expect(text).not.toBe(String(key));
        expect(text.length).toBeGreaterThan(0);
      }
    }
  });
});
