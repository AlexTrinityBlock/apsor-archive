// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";

import { buildMcpPreview, mcpServerPath } from "./mcp-preview";
import { buildToolPreview } from "./tool-preview";

describe("MCP tool previews", () => {
  test("reads an mcp listing with refresh states and pending names", () => {
    const preview = buildToolPreview("mcp", {
      mcp_mode: "list",
      tool_count: 1,
      pending_count: 2,
      mcp_servers: [
        {
          id: "kitchen",
          server_id: 7,
          name: "Kitchen",
          tools: ["get_state"],
          pending: ["call_service", "open_garage"],
          pending_count: 2,
          refresh: "refreshed",
        },
        { id: "garden", name: "Garden", tools: [], refresh: "failed" },
      ],
    });
    expect(preview).toEqual({
      kind: "mcpList",
      toolCount: 1,
      pendingCount: 2,
      servers: [
        {
          slug: "kitchen",
          serverId: 7,
          name: "Kitchen",
          tools: ["get_state"],
          pending: ["call_service", "open_garage"],
          pendingCount: 2,
          refresh: "refreshed",
        },
        {
          slug: "garden",
          serverId: null,
          name: "Garden",
          tools: [],
          pending: [],
          pendingCount: 0,
          refresh: "failed",
        },
      ],
    });
  });

  test("keeps an old mcp_tools listing readable", () => {
    const preview = buildToolPreview("mcp_tools", {
      mcp_servers: [{ id: "home", name: "Home", tools: ["get_state"] }],
      tool_count: 1,
    });
    expect(preview.kind).toBe("mcpList");
    if (preview.kind === "mcpList") {
      expect(preview.servers[0]?.refresh).toBe("stored");
      expect(preview.servers[0]?.pendingCount).toBe(0);
    }
  });

  test("reads an old mcp_tools(tool=X) result as a one-tool listing", () => {
    const preview = buildToolPreview("mcp_tools", {
      mcp_server: "home",
      mcp_tool: "get_state",
      tool: "mcp_tools",
      status: "ok",
    });
    expect(preview).toEqual({
      kind: "mcpList",
      toolCount: 1,
      pendingCount: 0,
      servers: [
        {
          slug: "home",
          serverId: null,
          name: "home",
          tools: ["get_state"],
          pending: [],
          pendingCount: 0,
          refresh: "stored",
        },
      ],
    });
  });

  test("reads a call from mcp and from the retired mcp_call", () => {
    const data = {
      mcp_server: "home",
      mcp_server_name: "Home",
      mcp_server_id: 3,
      mcp_tool: "get_state",
      mcp_is_error: false,
      mcp_text_preview: "state of light: on",
      mcp_text_truncated: false,
      mcp_omitted_count: 1,
      mcp_links: ["https://example.com/doc"],
      mcp_arguments: { entity: "light" },
    };
    const current = buildToolPreview("mcp", { ...data, mcp_mode: "call" });
    const old = buildToolPreview("mcp_call", data);
    expect(current).toEqual(old);
    expect(current).toEqual({
      kind: "mcpCall",
      server: "home",
      serverName: "Home",
      serverId: 3,
      tool: "get_state",
      isError: false,
      pending: false,
      text: "state of light: on",
      textTruncated: false,
      omittedCount: 1,
      links: ["https://example.com/doc"],
    });
  });

  test("marks a pending refusal so the card links to the server page", () => {
    const preview = buildMcpPreview({
      tool: "mcp",
      status: "error",
      error_code: "mcp_tool_pending",
      mcp_pending: true,
      mcp_server: "home",
      mcp_server_id: 3,
      mcp_tool: "open_garage",
    });
    expect(preview?.kind).toBe("mcpCall");
    if (preview?.kind === "mcpCall") {
      expect(preview.pending).toBe(true);
      expect(preview.isError).toBe(true);
      expect(mcpServerPath(preview.serverId)).toBe("/mcp/3");
    }
    expect(mcpServerPath(null)).toBe("/mcp");
  });

  test("leaves other MCP errors to the generic error card", () => {
    const preview = buildToolPreview("mcp", {
      tool: "mcp",
      status: "error",
      error_code: "invalid_tool_arguments",
      detail: "missing: tool",
    });
    expect(preview.kind).toBe("none");
  });
});
