// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { ToastProvider } from "../../component/Toast";
import { I18nProvider } from "../../i18n";
import type { ToolResultMeta } from "../types";
import { MemoryStepCard, memoryStepState, readMemoryStep } from "./MemoryStepCard";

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

describe("memory step card reference copy", () => {
  const render = (meta: ToolResultMeta): string => {
    // Bun's navigator reports no language, so pin one for locale detection
    // while rendering and put the runtime's own back afterwards.
    const original = (globalThis as { navigator?: unknown }).navigator;
    const pin = (value: unknown) =>
      Object.defineProperty(globalThis, "navigator", {
        value,
        configurable: true,
        writable: true,
      });
    pin({ language: "en", languages: ["en"] });
    try {
      return renderToStaticMarkup(
        createElement(
          I18nProvider,
          null,
          createElement(ToastProvider, null, createElement(MemoryStepCard, { meta })),
        ),
      );
    } finally {
      pin(original);
    }
  };
  const base: ToolResultMeta = {
    tool: "save_memory",
    status: "ok",
    errorCode: null,
    durationMs: null,
    arguments: { content: "draft" },
    resource: null,
    data: null,
    detail: null,
  };

  test("a saved memory shows MEMORY #id with its [memory:id] copy control", () => {
    const html = render({
      ...base,
      data: {
        mode: "save",
        memory_id: 9,
        memory: { memory_id: 9, title: "Recipe", content: "stored text" },
      },
    });
    expect(html).toContain("MEMORY #9");
    expect(html).toContain("memory-ref-copy");
    expect(html).toContain("[memory:9]");
  });

  test("a retirement lists every touched memory with its own copy control", () => {
    const html = render({
      ...base,
      arguments: { content: "", supersedes: [3, 4] },
      data: { mode: "deprecate", memory_ids: [3, 4] },
    });
    expect(html).toContain("[memory:3]");
    expect(html).toContain("[memory:4]");
    expect(html.match(/memory-ref-copy/g)?.length).toBe(2);
  });

  test("a write still saving has no id and no copy control yet", () => {
    const html = render({ ...base, status: "running" });
    expect(html).not.toContain("memory-ref-copy");
  });
});
