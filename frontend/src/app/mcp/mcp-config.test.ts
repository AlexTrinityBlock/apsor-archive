// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";

import {
  displayUrl,
  entryReady,
  errorLine,
  hasPlaceholder,
  parseMcpConfig,
  stripJsonComments,
} from "./mcp-config";

describe("MCP config paste parser", () => {
  test("reads Claude Code / Cursor mcpServers with several entries", () => {
    const outcome = parseMcpConfig(
      JSON.stringify({
        mcpServers: {
          home: {
            type: "http",
            url: "https://mcp.example.com/mcp",
            headers: { Authorization: "Bearer ${HA_TOKEN}" },
          },
          local: { command: "npx", args: ["-y", "some-server"] },
          legacy: { type: "sse", url: "https://mcp.example.com/sse" },
        },
      }),
    );
    expect(outcome.ok).toBe(true);
    if (!outcome.ok) return;
    expect(outcome.entries.map((entry) => entry.status)).toEqual(["ok", "stdio", "sse"]);
    const [home] = outcome.entries;
    expect(home.placeholderHeaders).toEqual(["Authorization"]);
    expect(home.headerNames).toEqual(["Authorization"]);
  });

  test("reads VS Code servers and a single bare object", () => {
    const vscode = parseMcpConfig('{"servers": {"notes": {"type": "http", "url": "https://n.example.com/mcp"}}}');
    expect(vscode.ok && vscode.entries[0].name).toBe("notes");
    const single = parseMcpConfig('{"name": "Weather", "url": "https://w.example.com/mcp"}');
    expect(single.ok && single.entries[0]).toMatchObject({ name: "Weather", status: "ok" });
    const serverUrl = parseMcpConfig('{"mcpServers": {"x": {"serverUrl": "https://x.example.com/mcp"}}}');
    expect(serverUrl.ok && serverUrl.entries[0].url).toBe("https://x.example.com/mcp");
  });

  test("accepts comments and trailing commas", () => {
    const text = `{
      // my servers
      "mcpServers": {
        "a": { "url": "https://a.example.com//mcp", }, /* note */
      },
    }`;
    const outcome = parseMcpConfig(text);
    expect(outcome.ok && outcome.entries[0].url).toBe("https://a.example.com//mcp");
    expect(JSON.parse(stripJsonComments('{"a": "https://x//y", // c\n}'))).toEqual({ a: "https://x//y" });
  });

  test("reports bad documents with a reason and a line", () => {
    expect(parseMcpConfig("   ")).toMatchObject({ ok: false, reason: "empty" });
    expect(parseMcpConfig("[1]")).toMatchObject({ ok: false, reason: "not_object" });
    expect(parseMcpConfig('{"hello": 1}')).toMatchObject({ ok: false, reason: "no_servers" });
    const broken = parseMcpConfig('{\n  "mcpServers": {\n    "a": nope\n  }\n}');
    expect(broken).toMatchObject({ ok: false, reason: "invalid_json" });
    // The line is best effort: it depends on the engine's error message.
    if (!broken.ok) expect([3, null]).toContain(broken.line);
    const text = '{\n  "a": nope\n}';
    expect(errorLine(text, new SyntaxError("Unexpected token at line 2 column 8"))).toBe(2);
    expect(errorLine(text, new SyntaxError("Unexpected token in JSON at position 9"))).toBe(2);
    expect(errorLine(text, new SyntaxError("Unexpected identifier"))).toBeNull();
    expect(parseMcpConfig("x".repeat(70_000))).toMatchObject({ ok: false, reason: "too_long" });
  });

  test("flags missing urls, websockets, and unknown transports", () => {
    const outcome = parseMcpConfig(
      '{"mcpServers": {"a": {"type": "http"}, "b": {"type": "ws", "url": "wss://b"}, "c": {"type": "grpc", "url": "https://c"}}}',
    );
    expect(outcome.ok && outcome.entries.map((entry) => entry.status)).toEqual([
      "missing_url",
      "ws",
      "unsupported",
    ]);
  });

  test("an entry is ready only when every placeholder is filled", () => {
    const outcome = parseMcpConfig(
      '{"mcpServers": {"a": {"url": "https://a.example.com/mcp", "headers": {"X-Key": "<your key>"}}}}',
    );
    if (!outcome.ok) throw new Error("parse failed");
    const [entry] = outcome.entries;
    expect(entryReady(entry, {})).toBe(false);
    expect(entryReady(entry, { "X-Key": "   " })).toBe(false);
    expect(entryReady(entry, { "X-Key": "k-123" })).toBe(true);
    expect(hasPlaceholder("${TOKEN}")).toBe(true);
    expect(hasPlaceholder("plain")).toBe(false);
  });

  test("display urls drop credentials and query strings", () => {
    expect(displayUrl("https://user:pw@mcp.example.com/mcp?key=secret")).toBe("mcp.example.com/mcp");
    expect(displayUrl("https://mcp.example.com/")).toBe("mcp.example.com");
  });
});
