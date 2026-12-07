// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";

import type {
  VectorSearchSettingsValuesSchema,
  VectorSearchStatusSchema,
} from "../../generated-apis-types/schemas";
import {
  invalidVectorFields,
  reembedPercent,
  shouldPollVectorStatus,
  vectorDraftEquals,
  vectorDraftFromValues,
  vectorValuesFromDraft,
} from "./vector-search-utils";

const DEFAULTS: VectorSearchSettingsValuesSchema = {
  mode: "hnsw",
  m: 16,
  ef_construction: 64,
  ef_search: 40,
  iterative_scan: "relaxed_order",
  max_scan_tuples: 20000,
  scan_mem_multiplier: 1,
};

function status(overrides: Partial<VectorSearchStatusSchema>): VectorSearchStatusSchema {
  return {
    model: "blink",
    dimension: 256,
    stale_chunks: 0,
    stale_accounts: 0,
    current_model_chunks: 100,
    wanted_index: null,
    index_ready: false,
    indexes: [],
    worker_state: "idle",
    last_error_code: null,
    resume_at: null,
    build_retry_at: null,
    last_build_seconds: null,
    updated_at: null,
    ...overrides,
  };
}

describe("vector search draft", () => {
  test("round-trips the stored values", () => {
    const draft = vectorDraftFromValues(DEFAULTS);
    expect(vectorDraftEquals(draft, DEFAULTS)).toBe(true);
    expect(vectorValuesFromDraft(draft)).toEqual(DEFAULTS);
    expect(invalidVectorFields(draft).size).toBe(0);
  });

  test("rejects out-of-range values and ef_construction below 2 × m", () => {
    const draft = vectorDraftFromValues(DEFAULTS);
    expect([...invalidVectorFields({ ...draft, ef_search: "0" })]).toEqual(["ef_search"]);
    expect([...invalidVectorFields({ ...draft, m: "40" })]).toEqual(["ef_construction"]);
    expect([...invalidVectorFields({ ...draft, m: "2.5" })]).toEqual(["m"]);
    expect(invalidVectorFields({ ...draft, scan_mem_multiplier: "1.5" }).size).toBe(0);
  });
});

describe("vector search status", () => {
  test("reports re-embed progress and polls while work remains", () => {
    expect(reembedPercent(status({}))).toBe(100);
    expect(reembedPercent(status({ stale_chunks: 300 }))).toBe(25);
    expect(shouldPollVectorStatus(status({}))).toBe(false);
    expect(shouldPollVectorStatus(status({ stale_chunks: 1 }))).toBe(true);
    expect(shouldPollVectorStatus(status({ wanted_index: "ix", index_ready: false }))).toBe(true);
    expect(shouldPollVectorStatus(status({ wanted_index: "ix", index_ready: true }))).toBe(false);
  });
});
