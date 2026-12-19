// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";

import { chunkPercent, ingestStages, stageCount, type IngestState } from "./url-download-ingest";

function ingest(patch: Partial<IngestState> = {}): IngestState {
  return {
    stage: "queued",
    chunks_total: null,
    contextualized: null,
    embedded: null,
    context_skipped: false,
    ...patch,
  };
}

function statuses(state: IngestState): string[] {
  return ingestStages(state).map((s) => `${s.id}:${s.status}`);
}

describe("chunkPercent", () => {
  test("floors, and reaches 100 only when every chunk is in", () => {
    expect(chunkPercent(312, 549)).toBe(56);
    expect(chunkPercent(548, 549)).toBe(99);
    expect(chunkPercent(549, 549)).toBe(100);
  });

  test("is null without a known total", () => {
    expect(chunkPercent(null, 10)).toBeNull();
    expect(chunkPercent(5, null)).toBeNull();
    expect(chunkPercent(0, 0)).toBeNull();
  });
});

describe("ingestStages", () => {
  test("slides the first stage before the chunk count is known", () => {
    for (const stage of ["queued", "chunking"] as const) {
      const [understand, index] = ingestStages(ingest({ stage }));
      expect(understand.status).toBe(stage === "queued" ? "pending" : "active");
      expect(index.status).toBe("pending");
    }
    const [understand] = ingestStages(ingest({ stage: "chunking" }));
    expect(understand.indeterminate).toBe(true);
    expect(stageCount(understand)).toBeNull();
  });

  test("counts contextualized chunks while understanding", () => {
    const [understand, index] = ingestStages(
      ingest({ stage: "contextualizing", chunks_total: 549, contextualized: 312 }),
    );
    expect(understand).toMatchObject({ status: "active", percent: 56, indeterminate: false });
    expect(stageCount(understand)).toEqual({ done: 312, total: 549 });
    expect(index.status).toBe("pending");
    expect(index.percent).toBeNull();
  });

  test("moves to indexing with understanding complete", () => {
    const [understand, index] = ingestStages(
      ingest({ stage: "embedding", chunks_total: 549, contextualized: 549, embedded: 96 }),
    );
    expect(understand).toMatchObject({ status: "done", percent: 100 });
    expect(stageCount(understand)).toEqual({ done: 549, total: 549 });
    expect(index).toMatchObject({ status: "active", percent: 17 });
  });

  test("skips understanding when contextual retrieval does not run", () => {
    const state = ingest({ stage: "embedding", chunks_total: 40, embedded: 10, context_skipped: true });
    const [understand, index] = ingestStages(state);
    expect(understand.status).toBe("skipped");
    expect(stageCount(understand)).toBeNull();
    expect(index).toMatchObject({ status: "active", percent: 25 });
  });

  test("completes both stages when finishing or done", () => {
    for (const stage of ["finishing", "done"] as const) {
      expect(statuses(ingest({ stage, chunks_total: 5 }))).toEqual([
        "understand:done",
        "index:done",
      ]);
    }
  });

  test("freezes a failed ingest where it stopped", () => {
    expect(statuses(ingest({ stage: "failed" }))).toEqual(["understand:pending", "index:pending"]);
    expect(
      statuses(ingest({ stage: "failed", chunks_total: 9, contextualized: 4 })),
    ).toEqual(["understand:active", "index:pending"]);
    expect(
      statuses(ingest({ stage: "failed", chunks_total: 9, contextualized: 9, embedded: 3 })),
    ).toEqual(["understand:active", "index:active"]);
  });
});
