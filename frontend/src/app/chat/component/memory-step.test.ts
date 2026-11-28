// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";

import { memoryStepState, readMemoryStep } from "./MemoryStepCard";

describe("memory step state", () => {
  test("a live or seeded write is saving", () => {
    expect(memoryStepState("running", null)).toBe("saving");
    expect(memoryStepState(null, null)).toBe("saving");
  });

  test("a successful write is saved", () => {
    expect(memoryStepState("ok", null)).toBe("saved");
  });

  test("a rejection is declined, any other error failed", () => {
    expect(memoryStepState("error", "memory_rejected")).toBe("declined");
    expect(memoryStepState("error", "tool_execution_failed")).toBe("failed");
  });
});

describe("memory step content", () => {
  test("prefers the saved memory and falls back to the arguments", () => {
    const saved = readMemoryStep(
      { content: "draft text" },
      {
        mode: "save",
        memory_id: 9,
        memory: { memory_id: 9, title: "Recipe", content: "stored text" },
      },
    );
    expect(saved).toEqual({
      deprecating: false,
      title: "Recipe",
      memoryId: 9,
      text: "stored text",
      retiredIds: [],
    });

    const pending = readMemoryStep({ content: "draft text" }, null);
    expect(pending.text).toBe("draft text");
    expect(pending.deprecating).toBe(false);
  });

  test("reads a retirement from its ids", () => {
    const pending = readMemoryStep({ supersedes: [3, 4] }, null);
    expect(pending.deprecating).toBe(true);
    expect(pending.retiredIds).toEqual([3, 4]);

    const done = readMemoryStep(
      { supersedes: [3] },
      { mode: "deprecate", memory_ids: [3] },
    );
    expect(done.deprecating).toBe(true);
    expect(done.retiredIds).toEqual([3]);
  });
});
