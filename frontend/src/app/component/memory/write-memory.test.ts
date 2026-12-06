// @ts-expect-error Bun provides this module at test time.
import { describe, expect, test } from "bun:test";

import {
  translate,
  translatePlural,
  type Translate,
  type TranslatePlural,
} from "../../i18n";
import {
  MEMORY_SUPERSEDE_LIMIT,
  nowLocalInput,
  parseSupersedes,
  savedMemoryMessage,
} from "./write-memory";

const t = ((key: string, values?: Record<string, unknown>) =>
  values ? `${key} ${JSON.stringify(values)}` : key) as unknown as Translate;
const tp: TranslatePlural = (key, count, vars) => translatePlural("en", key, count, vars);

describe("parseSupersedes", () => {
  test("accepts commas and whitespace, dedupes, keeps first-seen order", () => {
    expect(parseSupersedes(" 14, 12 14\n3 ", t)).toEqual({
      ids: [14, 12, 3],
      error: null,
    });
    expect(parseSupersedes("", t)).toEqual({ ids: [], error: null });
  });

  test("rejects non-numeric, zero, and too many ids", () => {
    expect(parseSupersedes("12, abc", t).error).toBe(
      "memory.writeDialog.supersedesInvalidFormat",
    );
    expect(parseSupersedes("0", t).error).toBe(
      "memory.writeDialog.supersedesPositive",
    );
    const many = Array.from(
      { length: MEMORY_SUPERSEDE_LIMIT + 1 },
      (_, index) => index + 1,
    ).join(",");
    expect(parseSupersedes(many, t).error).toBe(
      "memory.writeDialog.supersedesLimit",
    );
  });
});

describe("savedMemoryMessage", () => {
  test("names how many memories the save deprecated", () => {
    expect(savedMemoryMessage(t, tp, 7, 0)).toBe(
      'memory.writeDialog.savedToast {"id":7}',
    );
    expect(savedMemoryMessage(t, tp, 7, 1)).toBe(
      translate("en", "memory.writeDialog.savedToastWithDeprecatedOne", { id: 7, count: 1 }),
    );
    expect(savedMemoryMessage(t, tp, 7, 3)).toBe(
      translate("en", "memory.writeDialog.savedToastWithDeprecatedOther", { id: 7, count: 3 }),
    );
  });
});

test("nowLocalInput matches the datetime-local format", () => {
  expect(nowLocalInput()).toMatch(/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$/);
});
