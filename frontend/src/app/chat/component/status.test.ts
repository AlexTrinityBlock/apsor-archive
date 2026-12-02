// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";

import { translate, type Translate } from "../../i18n/translate";
import { finishReasonLabel } from "./status";

const tFor =
  (locale: "en" | "zh-TW" | "zh-CN"): Translate =>
  (key, vars) =>
    translate(locale, key, vars);

describe("finish reason labels", () => {
  test("known reasons are localized", () => {
    const en = tFor("en");
    expect(finishReasonLabel("stop", en)).toBe("Completed");
    expect(finishReasonLabel("tool_calls", en)).toBe("Tool calls");
    expect(finishReasonLabel("length", en)).toBe("Length limit");
    expect(finishReasonLabel("content_filter", en)).toBe("Filtered");
    expect(finishReasonLabel("ERROR", en)).toBe("Error");
    expect(finishReasonLabel("stop", tFor("zh-TW"))).toBe("已完成");
    expect(finishReasonLabel("tool_calls", tFor("zh-CN"))).toBe("调用工具");
  });

  test("unknown reasons stay verbatim", () => {
    expect(finishReasonLabel("max_tokens_custom", tFor("en"))).toBe("max_tokens_custom");
  });
});
