// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";

import {
  failureHintKey,
  failureTitleKey,
  isFailureCategory,
  providerErrorRows,
  readProviderErrorDetails,
} from "./provider-error";

describe("provider error details", () => {
  test("reads the stored record and lists its rows in display order", () => {
    const details = readProviderErrorDetails({
      category: "output_limit",
      status_code: null,
      message: "output limit reached before an answer",
      endpoint: "main",
      model: "deepseek-flash",
      attempt: 1,
      max_attempts: 2,
      finish_reason: "length",
      tool: "text_edit",
      argument_chars: 12000,
    });
    expect(details?.tool).toBe("text_edit");
    expect(details?.argumentChars).toBe(12000);
    const rows = providerErrorRows(details!);
    expect(rows.map((row) => row.key)).toEqual([
      "chat.failure.details.category",
      "chat.failure.details.message",
      "chat.failure.details.endpoint",
      "chat.failure.details.model",
      "chat.failure.details.attempt",
      "chat.failure.details.finishReason",
      "chat.failure.details.tool",
      "chat.failure.details.argumentChars",
    ]);
    expect(rows.find((row) => row.key === "chat.failure.details.attempt")?.value).toBe(
      "1/2",
    );
  });

  test("anything that is not a record has no details", () => {
    expect(readProviderErrorDetails(null)).toBeNull();
    expect(readProviderErrorDetails("HTTP 500")).toBeNull();
  });

  test("every category has its own headline and hint keys", () => {
    expect(isFailureCategory("provider_insufficient_balance")).toBe(true);
    expect(isFailureCategory("agent_error")).toBe(false);
    expect(failureTitleKey("provider_rate_limited")).toBe(
      "chat.failure.provider_rate_limited.title",
    );
    expect(failureHintKey("context_too_long")).toBe("chat.failure.context_too_long.hint");
  });
});
