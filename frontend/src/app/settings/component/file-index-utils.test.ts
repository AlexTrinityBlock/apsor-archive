// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";

import type {
  FileIndexLimitsSchema,
  FileIndexPresetSchema,
  FileIndexRebuildJobSchema,
} from "../../generated-apis-types/schemas";
import {
  draftEquals,
  draftFromPreset,
  draftFromValues,
  fieldRanges,
  invalidFields,
  isActiveJob,
  matchingPreset,
  progressPercent,
  shouldPoll,
  valuesFromDraft,
} from "./file-index-utils";

const LIMITS: FileIndexLimitsSchema = {
  token_size_min: 64,
  token_size_max: 2048,
  char_size_min: 1000,
  char_size_max: 20000,
  top_k_min: 1,
  top_k_max: 30,
};

const PRESETS: FileIndexPresetSchema[] = [
  {
    id: "precise",
    chunk_unit: "tokens",
    chunk_size: 256,
    chunk_overlap: 32,
    file_search_top_k: 16,
    profile_key: "tokens:256:32:c1+e1",
  },
  {
    id: "balanced",
    chunk_unit: "tokens",
    chunk_size: 256,
    chunk_overlap: 32,
    file_search_top_k: 8,
    profile_key: "tokens:256:32:c1+e1",
  },
  {
    id: "legacy",
    chunk_unit: "chars",
    chunk_size: 4000,
    chunk_overlap: 500,
    file_search_top_k: 8,
    profile_key: "chars:4000:500:c1",
  },
];

function job(overrides: Partial<FileIndexRebuildJobSchema>): FileIndexRebuildJobSchema {
  return {
    id: 1,
    status: "running",
    scope: "outdated",
    target_profile: "tokens:256:32:c1+e1",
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
  preset: "precise",
  chunk_unit: "tokens",
  chunk_size: 256,
  chunk_overlap: 32,
  file_search_top_k: 16,
  memory_search_top_k: 20,
  summary_search_top_k: 12,
});

describe("file index utils", () => {
  test("presets round-trip and custom values are detected", () => {
    const precise = draftFromPreset(PRESETS[0], BASE_DRAFT);
    expect(matchingPreset(precise, PRESETS)).toBe("precise");
    expect(matchingPreset({ ...precise, file_search_top_k: "8" }, PRESETS)).toBe("balanced");
    expect(matchingPreset({ ...precise, chunk_size: "300" }, PRESETS)).toBe("custom");
    expect(valuesFromDraft(precise)).toEqual({
      preset: "precise",
      chunk_unit: "tokens",
      chunk_size: 256,
      chunk_overlap: 32,
      file_search_top_k: 16,
      memory_search_top_k: 20,
      summary_search_top_k: 12,
    });
    expect(draftEquals(precise, valuesFromDraft(precise))).toBe(true);
    expect(draftFromValues(valuesFromDraft(precise))).toEqual(precise);
  });

  test("ranges follow the unit and overlap is at most half the size", () => {
    const tokens = { ...draftFromPreset(PRESETS[0], BASE_DRAFT), preset: "custom" as const };
    expect(fieldRanges(tokens, LIMITS).chunk_size).toEqual({ min: 64, max: 2048 });
    expect(fieldRanges(tokens, LIMITS).chunk_overlap).toEqual({ min: 0, max: 128 });
    const chars = { ...draftFromPreset(PRESETS[2], BASE_DRAFT), preset: "custom" as const };
    expect(fieldRanges(chars, LIMITS).chunk_size).toEqual({ min: 1000, max: 20000 });
    expect(invalidFields(tokens, LIMITS)).toEqual({});
    expect(Object.keys(invalidFields({ ...tokens, chunk_overlap: "200" }, LIMITS))).toEqual([
      "chunk_overlap",
    ]);
    expect(Object.keys(invalidFields({ ...tokens, chunk_size: "12.5" }, LIMITS))).toEqual([
      "chunk_size",
    ]);
    expect(Object.keys(invalidFields({ ...tokens, file_search_top_k: "" }, LIMITS))).toEqual([
      "file_search_top_k",
    ]);
    expect(
      Object.keys(
        invalidFields({ ...tokens, memory_search_top_k: "31", summary_search_top_k: "0" }, LIMITS),
      ),
    ).toEqual(["memory_search_top_k", "summary_search_top_k"]);
  });

  test("presets keep the memory and summary limits; missing values default to 16", () => {
    const balanced = draftFromPreset(PRESETS[1], BASE_DRAFT);
    expect(balanced.file_search_top_k).toBe("8");
    expect(balanced.memory_search_top_k).toBe("20");
    expect(balanced.summary_search_top_k).toBe("12");
    expect(matchingPreset({ ...balanced, memory_search_top_k: "5" }, PRESETS)).toBe("balanced");
    const legacy = draftFromValues({
      preset: "precise",
      chunk_unit: "tokens",
      chunk_size: 256,
      chunk_overlap: 32,
      file_search_top_k: 16,
    });
    expect(legacy.memory_search_top_k).toBe("16");
    expect(legacy.summary_search_top_k).toBe("16");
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
