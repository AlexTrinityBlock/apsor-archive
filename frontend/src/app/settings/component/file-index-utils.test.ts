// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";

import type {
  FileIndexLimitsSchema,
  FileIndexRebuildJobSchema,
} from "../../generated-apis-types/schemas";
import {
  draftEquals,
  draftFromValues,
  fieldRange,
  invalidFields,
  isActiveJob,
  progressPercent,
  shouldPoll,
  valuesFromDraft,
} from "./file-index-utils";

const LIMITS: FileIndexLimitsSchema = { top_k_min: 1, top_k_max: 256 };

function job(overrides: Partial<FileIndexRebuildJobSchema>): FileIndexRebuildJobSchema {
  return {
    id: 1,
    status: "running",
    scope: "outdated",
    requested_by: "self",
    files_total: 10,
    files_done: 0,
    files_skipped: 0,
    chunks_written: 0,
    contexts_generated: 0,
    contexts_missing: 0,
    error_code: null,
    created_at: "2026-12-01T00:00:00Z",
    started_at: null,
    finished_at: null,
    updated_at: "2026-12-01T00:00:00Z",
    ...overrides,
  };
}

const BASE_DRAFT = draftFromValues({
  file_search_top_k: 16,
  memory_search_top_k: 20,
  summary_search_top_k: 12,
});

describe("file index utils", () => {
  test("values round-trip through the draft", () => {
    expect(valuesFromDraft(BASE_DRAFT)).toEqual({
      file_search_top_k: 16,
      memory_search_top_k: 20,
      summary_search_top_k: 12,
    });
    expect(draftEquals(BASE_DRAFT, valuesFromDraft(BASE_DRAFT))).toBe(true);
    expect(draftEquals({ ...BASE_DRAFT, file_search_top_k: " 16 " }, valuesFromDraft(BASE_DRAFT))).toBe(
      true,
    );
    expect(draftEquals({ ...BASE_DRAFT, file_search_top_k: "8" }, valuesFromDraft(BASE_DRAFT))).toBe(
      false,
    );
  });

  test("every count is a whole number within the candidate pool", () => {
    expect(fieldRange(LIMITS)).toEqual({ min: 1, max: 256 });
    expect(invalidFields(BASE_DRAFT, LIMITS)).toEqual({});
    expect(Object.keys(invalidFields({ ...BASE_DRAFT, file_search_top_k: "" }, LIMITS))).toEqual([
      "file_search_top_k",
    ]);
    expect(
      Object.keys(
        invalidFields(
          { ...BASE_DRAFT, memory_search_top_k: "257", summary_search_top_k: "0" },
          LIMITS,
        ),
      ),
    ).toEqual(["memory_search_top_k", "summary_search_top_k"]);
    expect(Object.keys(invalidFields({ ...BASE_DRAFT, file_search_top_k: "1.5" }, LIMITS))).toEqual(
      ["file_search_top_k"],
    );
  });

  test("missing values default to 16", () => {
    const draft = draftFromValues({});
    expect(draft.file_search_top_k).toBe("16");
    expect(draft.memory_search_top_k).toBe("16");
    expect(draft.summary_search_top_k).toBe("16");
  });

  test("job progress and polling", () => {
    expect(progressPercent(job({ files_done: 3, files_skipped: 1 }))).toBe(40);
    expect(progressPercent(job({ files_total: 0 }))).toBe(0);
    expect(isActiveJob(job({ status: "paused" }))).toBe(true);
    expect(shouldPoll(job({ status: "paused" }))).toBe(false);
    expect(shouldPoll(job({ status: "queued" }))).toBe(true);
    expect(isActiveJob(job({ status: "completed" }))).toBe(false);
    expect(isActiveJob(null)).toBe(false);
  });
});
