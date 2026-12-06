// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";

import { createFormatters } from "./format";
import { translate, translatePlural } from "./translate";

describe("translatePlural", () => {
  test("picks the English form from Intl.PluralRules", () => {
    expect(translatePlural("en", "library.units.file", 1)).toBe(
      translate("en", "library.units.fileOne", { count: 1 }),
    );
    expect(translatePlural("en", "library.units.file", 0)).toBe(
      translate("en", "library.units.fileOther", { count: 0 }),
    );
    expect(translatePlural("en", "library.units.file", 2)).toBe(
      translate("en", "library.units.fileOther", { count: 2 }),
    );
  });

  test("Chinese has only the `other` category", () => {
    expect(translatePlural("zh-TW", "library.units.file", 1)).toBe(
      translate("zh-TW", "library.units.fileOther", { count: 1 }),
    );
    expect(translatePlural("zh-CN", "library.units.file", 1)).toBe(
      translate("zh-CN", "library.units.fileOther", { count: 1 }),
    );
  });

  test("a caller's count value wins over the raw number", () => {
    expect(translatePlural("en", "library.units.file", 1200, { count: "1,200" })).toBe(
      translate("en", "library.units.fileOther", { count: "1,200" }),
    );
  });
});

describe("formatBytes", () => {
  test("keeps the binary units and formats digits for the locale", () => {
    const { formatBytes } = createFormatters("en");
    expect(formatBytes(512)).toBe("512 B");
    expect(formatBytes(1536)).toBe("1.5 KB");
    expect(formatBytes(1024 * 1024 * 12.4)).toBe("12 MB");
    expect(formatBytes(1024 * 1023)).toBe("1,023 KB");
    expect(formatBytes(-1)).toBe("—");
  });
});
