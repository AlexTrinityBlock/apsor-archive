// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";

import type { AgentEntrySchema } from "../generated-apis-types/schemas";
import {
  isCarriedCopy,
  continuedEntryIds,
  readAssistantMeta,
  readProviderFailureNotice,
  readRetryState,
} from "./types";

function entry(
  id: number,
  kind: AgentEntrySchema["kind"],
  data: Record<string, unknown>,
  model: AgentEntrySchema["model"],
): AgentEntrySchema {
  return {
    by_run_id: 1,
    speaker: null,
    tool_status: null,
    commit_seq: id,
    conversation_id: 1,
    created_at: "2026-01-01T00:00:00Z",
    data,
    edits: null,
    head_entry_id: null,
    id,
    kind,
    model,
  };
}

function user(id: number, text: string) {
  return entry(id, "pi.user", {}, [{ role: "user", content: text }]);
}

function assistant(id: number, text: string, data: Record<string, unknown> = {}) {
  return entry(id, "pi.assistant", data, [{ role: "assistant", content: text }]);
}

function providerNotice(id: number, data: Record<string, unknown>) {
  return entry(
    id,
    "ui.notice",
    { reason: "provider_failure", ...data },
    // The model-visible note the reading view never renders.
    [{ role: "user", content: "<notice>The provider failed.</notice>" }],
  );
}

const FINAL_FAILURE = {
  finish_reason: "error",
  error: {
    code: "provider_overloaded",
    detail: "The provider is overloaded.",
    provider: { category: "provider_overloaded", status_code: 529 },
  },
};

describe("retry state with provider-failure notices", () => {
  test("a notice after a final failure keeps the failure's retry bar", () => {
    const state = readRetryState(
      [
        user(1, "Summarize the letters."),
        assistant(2, "", FINAL_FAILURE),
        providerNotice(3, { category: "provider_overloaded", action: "stopped" }),
      ],
      null,
      "en",
    );
    expect(state.retryable).toBe(true);
    expect(state.errorCode).toBe("provider_overloaded");
    expect(state.provider?.statusCode).toBe(529);
  });

  test("any other notice after a failure is ignored too", () => {
    const state = readRetryState(
      [
        user(1, "Hi"),
        assistant(2, "", FINAL_FAILURE),
        entry(3, "ui.notice", { message: "A quiet note." }, []),
      ],
      null,
      "en",
    );
    expect(state.retryable).toBe(true);
  });

  test("a recovered failure followed by an answer is not retryable", () => {
    const state = readRetryState(
      [
        user(1, "Hi"),
        assistant(2, "", {
          finish_reason: "error",
          recovery: "compaction",
          error: { code: "context_too_long", detail: "Too long." },
        }),
        providerNotice(3, { category: "context_too_long", action: "compaction" }),
        assistant(4, "The answer."),
      ],
      null,
      "en",
    );
    expect(state.retryable).toBe(false);
  });
});

describe("provider-failure notices", () => {
  test("read the category, the endpoint, and the action", () => {
    const notice = readProviderFailureNotice(
      providerNotice(5, {
        category: "provider_timeout",
        endpoint: "Primary",
        model: "deepseek-chat",
        status_code: 504,
        action: "retry",
      }),
    );
    expect(notice).toEqual({
      category: "provider_timeout",
      endpoint: "Primary",
      model: "deepseek-chat",
      statusCode: 504,
      errorCode: null,
      message: null,
      action: "retry",
    });
  });

  test("other notices are not provider failures", () => {
    expect(
      readProviderFailureNotice(entry(6, "ui.notice", { message: "Hello" }, [])),
    ).toBeNull();
    expect(readProviderFailureNotice(assistant(7, "Hi"))).toBeNull();
  });

  test("an unknown action is left unsaid", () => {
    const notice = readProviderFailureNotice(
      providerNotice(8, { category: "provider_error", action: "teleported" }),
    );
    expect(notice?.action).toBeNull();
  });
});

describe("assistant meta for cut-off and recovered steps", () => {
  test("a cut-off answer is marked truncated, not failed", () => {
    const meta = readAssistantMeta(
      assistant(9, "The first half", { finish_reason: "length", truncated: true }),
    );
    expect(meta.truncated).toBe(true);
    expect(meta.finishReason).toBe("length");
    expect(meta.error).toBeNull();
  });

  test("an ordinary answer is not truncated", () => {
    expect(readAssistantMeta(assistant(10, "Done.")).truncated).toBe(false);
  });

  test("the recovery kind of a failed step is read, including continue", () => {
    const meta = readAssistantMeta(
      assistant(11, "", {
        recovery: "continue",
        error: { code: "output_limit", detail: "Cut off." },
      }),
    );
    expect(meta.error?.recovery).toBe("continue");
    const unknown = readAssistantMeta(
      assistant(12, "", { recovery: "magic", error: { code: "x", detail: "y" } }),
    );
    expect(unknown.error?.recovery).toBeNull();
  });

  test("a cut-off answer is continued only when a later entry names it", () => {
    const continued = continuedEntryIds([
      user(1, "Hi"),
      assistant(2, "Half", { truncated: true }),
      assistant(3, "and the rest.", { continued_from_entry_id: 2 }),
      assistant(4, "Cut again", { truncated: true }),
      user(5, "Next"),
      assistant(6, "A later reply."),
    ]);
    expect([...continued]).toEqual([2]);
    expect(continued.has(4)).toBe(false);
    expect(continuedEntryIds([user(1, "Hi")]).size).toBe(0);
  });
});

describe("carried provider-failure records", () => {
  test("a record carried past a compaction boundary is shown once", () => {
    const record = { reason: "provider_failure", category: "output_limit", action: "compaction" };
    const original = entry(5, "ui.notice", record, [{ role: "user", content: "<provider_failure />" }]);
    const copy = entry(
      9,
      "ui.notice",
      { ...record, carried_from_entry_id: 5 },
      [{ role: "user", content: "<provider_failure />" }],
    );
    expect(isCarriedCopy(original)).toBe(false);
    expect(isCarriedCopy(copy)).toBe(true);
  });
});
