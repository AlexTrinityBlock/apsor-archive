// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";

import { mcp as en } from "../i18n/locales/en/mcp";
import {
  MCP_ERROR_CODES,
  allowAvailable,
  defaultPermission,
  effectivePermission,
  filterTools,
  mcpErrorCopy,
  serverHealth,
} from "./mcp-rules";

function lookup(key: string): unknown {
  return key
    .split(".")
    .slice(1)
    .reduce<unknown>(
      (node, part) =>
        typeof node === "object" && node !== null ? (node as Record<string, unknown>)[part] : undefined,
      en,
    );
}

describe("MCP error copy", () => {
  test("every stable code has a title and a hint", () => {
    for (const code of MCP_ERROR_CODES) {
      const copy = mcpErrorCopy(code);
      expect(typeof lookup(copy.title)).toBe("string");
      expect(typeof lookup(copy.hint)).toBe("string");
    }
  });

  test("unknown and missing codes use the generic copy", () => {
    expect(mcpErrorCopy("something_new").title).toBe("mcp.errors.unknown.title");
    expect(mcpErrorCopy(null).hint).toBe("mcp.errors.unknown.hint");
    expect(typeof lookup("mcp.errors.unknown.title")).toBe("string");
  });
});

describe("MCP permission rules", () => {
  test("Allow is offered for read-only tools or once the switch is off", () => {
    expect(allowAvailable(true, true)).toBe(true);
    expect(allowAvailable(false, true)).toBe(false);
    expect(allowAvailable(false, false)).toBe(true);
  });

  test("the switch forces Ask on changing tools without losing the choice", () => {
    const changing = { read_only: false, permission: "allow" as const };
    expect(effectivePermission(changing, true)).toBe("ask");
    expect(effectivePermission(changing, false)).toBe("allow");
    expect(effectivePermission({ read_only: true, permission: "allow" }, true)).toBe("allow");
    expect(effectivePermission({ read_only: true, permission: "off" }, false)).toBe("off");
    expect(effectivePermission({ read_only: false, permission: "ask" }, false)).toBe("ask");
  });

  test("new tools start at Allow only when read-only", () => {
    expect(defaultPermission(true)).toBe("allow");
    expect(defaultPermission(false)).toBe("ask");
  });

  test("server health prefers disabled, then the last test", () => {
    expect(serverHealth({ enabled: false, last_test_status: "ok" })).toBe("disabled");
    expect(serverHealth({ enabled: true, last_test_status: "ok" })).toBe("ok");
    expect(serverHealth({ enabled: true, last_test_status: "error" })).toBe("error");
    expect(serverHealth({ enabled: true, last_test_status: null })).toBe("unknown");
  });

  test("the tool filter matches every word in name, title, or description", () => {
    const tools = [
      { name: "get_state", description: "Read an entity state." },
      { name: "call_service", description: "Run a service.", title: "Service caller" },
    ];
    expect(filterTools(tools, "")).toHaveLength(2);
    expect(filterTools(tools, "SERVICE run").map((tool) => tool.name)).toEqual(["call_service"]);
    expect(filterTools(tools, "entity read").map((tool) => tool.name)).toEqual(["get_state"]);
  });
});
