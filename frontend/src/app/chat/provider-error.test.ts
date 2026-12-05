// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";

import { translate } from "../i18n/translate";
import {
  FAILURE_CATEGORIES,
  failureHintKey,
  failureTitleKey,
  isFailureCategory,
  isNonRetryableCategory,
  providerAttemptRows,
  providerErrorRows,
  readProviderErrorDetails,
  recoveredFailureCopy,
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
    expect(isFailureCategory("provider_empty_response")).toBe(true);
  });

  test("every category's copy exists in every locale", () => {
    for (const locale of ["en", "zh-TW", "zh-CN"] as const) {
      for (const code of FAILURE_CATEGORIES) {
        expect(translate(locale, failureTitleKey(code))).not.toBe(failureTitleKey(code));
        expect(translate(locale, failureHintKey(code))).not.toBe(failureHintKey(code));
      }
    }
  });

  test("only key, balance, model, and request errors are not worth retrying", () => {
    expect(isNonRetryableCategory("provider_auth_failed")).toBe(true);
    expect(isNonRetryableCategory("provider_invalid_request")).toBe(true);
    expect(isNonRetryableCategory("provider_overloaded")).toBe(false);
    expect(isNonRetryableCategory("provider_empty_response")).toBe(false);
    expect(isNonRetryableCategory(null)).toBe(false);
  });
});

describe("earlier attempts on other endpoints", () => {
  test("are read in order, and empty records are dropped", () => {
    const details = readProviderErrorDetails({
      category: "provider_overloaded",
      endpoint: "Backup",
      status_code: 529,
      attempts: [
        {
          endpoint: "Primary",
          model: "deepseek-chat",
          category: "provider_server_error",
          status_code: 500,
          message: "Internal error",
          request_id: "req-1",
        },
        {},
        "not a record",
        { endpoint: "Second" },
      ],
    });
    expect(details?.endpoint).toBe("Backup");
    expect(details?.attempts.map((attempt) => attempt.endpoint)).toEqual([
      "Primary",
      "Second",
    ]);
    const rows = providerAttemptRows(details!.attempts[0]!);
    expect(rows.map((row) => row.key)).toEqual([
      "chat.failure.details.category",
      "chat.failure.details.status",
      "chat.failure.details.message",
      "chat.failure.details.requestId",
      "chat.failure.details.model",
    ]);
  });

  test("a record without attempts has none", () => {
    expect(readProviderErrorDetails({ category: "provider_timeout" })?.attempts).toEqual([]);
  });
});

describe("recovered failure copy", () => {
  test("a compaction recovery names what happened and what was done", () => {
    expect(recoveredFailureCopy("context_too_long", "compaction", null)).toEqual({
      title: "chat.failure.context_too_long.title",
      line: "chat.failure.recovery.compacted",
    });
    expect(recoveredFailureCopy("output_limit", "compaction", null).title).toBe(
      "chat.failure.recovery.reasoningCutTitle",
    );
  });

  test("a cut-off tool call never mentions reasoning", () => {
    const viaRecovery = recoveredFailureCopy("output_limit", "retry", null);
    const viaTool = recoveredFailureCopy(
      "output_limit",
      "compaction",
      readProviderErrorDetails({ tool: "text_edit", argument_chars: 9000 }),
    );
    for (const copy of [viaRecovery, viaTool]) {
      expect(copy).toEqual({
        title: "chat.failure.recovery.toolCutTitle",
        line: "chat.failure.recovery.toolRetried",
      });
      expect(translate("en", copy.title).toLowerCase()).not.toContain("reasoning");
      expect(translate("en", copy.line).toLowerCase()).not.toContain("reasoning");
    }
  });

  test("a continued answer says the text was kept", () => {
    expect(recoveredFailureCopy("output_limit", "continue", null)).toEqual({
      title: "chat.failure.recovery.answerCutTitle",
      line: "chat.failure.recovery.continued",
    });
  });

  test("recovered context copy never asks for a new conversation", () => {
    const copy = recoveredFailureCopy("context_too_long", "compaction", null);
    expect(translate("en", copy.line)).not.toContain("new conversation");
  });
});

describe("transient hints", () => {
  test("never claim a retry already happened", () => {
    for (const code of [
      "provider_rate_limited",
      "provider_overloaded",
      "provider_server_error",
      "provider_timeout",
      "provider_network_error",
      "provider_empty_response",
    ] as const) {
      expect(translate("en", failureHintKey(code)).toLowerCase()).not.toContain(
        "already retried",
      );
    }
  });
});
