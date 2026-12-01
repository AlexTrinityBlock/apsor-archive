// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";

import type { AgentToolStatusSchema } from "../generated-apis-types/schemas";
import { toolStatusLines } from "./tool-status";

const WEB_OFF =
  '<tool_status><web_access reason="no_provider" state="off" tools="web_fetch,web_search" /></tool_status>';

function status(
  overrides: Partial<AgentToolStatusSchema> = {},
): AgentToolStatusSchema {
  return {
    format: "tool_status",
    injected: WEB_OFF,
    agent_status: `<agent_status>\n  ${WEB_OFF}\n</agent_status>`,
    withheld: [
      { tool: "web_fetch", group: "web_access", reason: "no_provider" },
      { tool: "web_search", group: "web_access", reason: "no_provider" },
    ],
    ...overrides,
  };
}

describe("toolStatusLines", () => {
  test("one shared reason becomes one line for the group", () => {
    expect(toolStatusLines(status())).toEqual([
      {
        group: "web_access",
        partial: false,
        reasons: [{ reason: "no_provider", tools: ["web_fetch", "web_search"] }],
      },
    ]);
  });

  test("mixed reasons and partial groups stay explicit", () => {
    const lines = toolStatusLines(
      status({
        injected:
          '<tool_status><librarian_memory reason="no_librarian" state="off" tools="recall_my_memories" /><web_access reason="web_fetch:allowance_exhausted" state="partial" tools="web_fetch" /></tool_status>',
        withheld: [
          {
            tool: "recall_my_memories",
            group: "librarian_memory",
            reason: "no_librarian",
          },
          {
            tool: "web_fetch",
            group: "web_access",
            reason: "allowance_exhausted",
          },
        ],
      }),
    );
    expect(lines.map((line) => [line.group, line.partial])).toEqual([
      ["librarian_memory", false],
      ["web_access", true],
    ]);
    expect(lines[1]?.reasons).toEqual([
      { reason: "allowance_exhausted", tools: ["web_fetch"] },
    ]);
  });

  test("a legacy attribute record never reports a partial group", () => {
    const lines = toolStatusLines(
      status({
        format: "unavailable_tool_names",
        injected: 'unavailable_tool_names="web_fetch,web_search"',
      }),
    );
    expect(lines).toHaveLength(1);
    expect(lines[0]?.partial).toBe(false);
  });
});
