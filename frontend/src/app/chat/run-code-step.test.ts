// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";

import type { Locale } from "../i18n";
import { translate, translatePlural } from "../i18n/translate";
import {
  clipLines,
  isProgramLookup,
  lineCount,
  lookedUpTools,
  programCallId,
  programToolCalls,
  runCodePhase,
  runCodeSummary,
} from "./run-code-step";
import type { JsonRecord, ToolResultMeta } from "./types";

function meta(tool: string, data: JsonRecord | null = null): ToolResultMeta {
  return {
    tool,
    status: "ok",
    errorCode: null,
    durationMs: null,
    arguments: null,
    resource: null,
    data,
    detail: null,
  };
}

function summary(locale: Locale, status: string | null, calls: number): string {
  return runCodeSummary(
    runCodePhase(status),
    calls,
    (key, vars) => translate(locale, key, vars),
    (key, count, vars) => translatePlural(locale, key, count, vars),
  );
}

describe("lineCount", () => {
  test("counts lines, ignoring one trailing newline", () => {
    expect(lineCount("")).toBe(0);
    expect(lineCount("one")).toBe(1);
    expect(lineCount("one\ntwo\n")).toBe(2);
    expect(lineCount("one\n\nthree")).toBe(3);
  });
});

describe("clipLines", () => {
  const lines = (count: number) =>
    Array.from({ length: count }, (_, index) => `line ${index + 1}`).join("\n");

  test("keeps a short block whole", () => {
    expect(clipLines(lines(20))).toEqual({ text: lines(20), clipped: false });
    expect(clipLines(`${lines(20)}\n`)).toEqual({ text: `${lines(20)}\n`, clipped: false });
  });

  test("shows the first lines of a long block", () => {
    const clipped = clipLines(lines(45));
    expect(clipped.clipped).toBe(true);
    expect(lineCount(clipped.text)).toBe(20);
    expect(clipped.text.endsWith("line 20")).toBe(true);
  });

  test("clips one huge line by characters", () => {
    const repr = `[${"{'id': 'read_file'}, ".repeat(500)}]`;
    const clipped = clipLines(repr, 20, 100);
    expect(clipped.clipped).toBe(true);
    expect(clipped.text.length).toBeLessThanOrEqual(100);
    expect(repr.startsWith(clipped.text)).toBe(true);
  });
});

describe("program steps", () => {
  const steps = [
    meta("search_tools"),
    meta("get_tools", {
      tools: [
        { id: "read_file", source: "builtin" },
        { id: "web_search", source: "builtin" },
      ],
    }),
    meta("read_file"),
    meta("get_tools", { tools: [{ id: "read_file", source: "builtin" }] }),
    meta("web_search"),
  ];

  test("tool lookups are not tool calls", () => {
    expect(isProgramLookup("search_tools")).toBe(true);
    expect(isProgramLookup("get_tools")).toBe(true);
    expect(isProgramLookup("read_file")).toBe(false);
    expect(isProgramLookup(null)).toBe(false);
    expect(programToolCalls(steps).map((step) => step.tool)).toEqual([
      "read_file",
      "web_search",
    ]);
  });

  test("names each tool read with get_tools once, in order", () => {
    expect(lookedUpTools(steps)).toEqual(["read_file", "web_search"]);
    expect(lookedUpTools([meta("get_tools", { tools: "bad" })])).toEqual([]);
  });
});

describe("runCodeSummary", () => {
  test("names the phase and counts the real tool calls", () => {
    expect(summary("en", "ok", 0)).toBe("Tool call script");
    expect(summary("en", "ok", 1)).toBe("Tool call script · 1 tool call");
    expect(summary("en", "ok", 2)).toBe("Tool call script · 2 tool calls");
    expect(summary("en", "running", 1)).toBe("Running tool call script… · 1 tool call");
    expect(summary("en", "error", 0)).toBe("Tool call script failed");
  });

  test("reads naturally in Chinese", () => {
    expect(summary("zh-TW", "ok", 2)).toBe("工具調用指令 · 呼叫 2 個工具");
    expect(summary("zh-TW", "running", 0)).toBe("正在執行工具調用指令…");
    expect(summary("zh-CN", "error", 1)).toBe("工具调用指令执行失败 · 调用 1 个工具");
  });
});

describe("runCodePhase", () => {
  test("maps a recorded status to a phase", () => {
    expect(runCodePhase("running")).toBe("running");
    expect(runCodePhase("pending")).toBe("running");
    expect(runCodePhase("ok")).toBe("done");
    expect(runCodePhase(null)).toBe("done");
    expect(runCodePhase("error")).toBe("failed");
  });

  test("a program paused on an approval is waiting", () => {
    expect(runCodePhase("awaiting approval")).toBe("waiting");
    expect(runCodePhase("running", [{ status: "ok" }, { status: "awaiting approval" }])).toBe(
      "waiting",
    );
    expect(runCodePhase("running", [{ status: "ok" }])).toBe("running");
  });
});

describe("programCallId", () => {
  test("reads the program a nested call belongs to", () => {
    expect(programCallId("call_1#2")).toBe("call_1");
    expect(programCallId("call_1")).toBeNull();
  });
});
