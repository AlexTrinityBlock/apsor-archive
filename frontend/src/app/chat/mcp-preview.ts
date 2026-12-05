/**
 * Readable previews of the agent's MCP tool results.
 *
 * `mcp` (archive-tools-v35) lists servers and tools or runs one tool; the
 * retired `mcp_tools` and `mcp_call` of older conversations record the same
 * `data` shapes, so one reader serves all three names. Only the interface
 * payload is read; the model-facing XML never is.
 */
import { isRecord, numberValue, stringValue, type JsonRecord } from "./types";

export const MCP_TOOL_NAMES: ReadonlySet<string> = new Set([
  "mcp",
  "mcp_tools",
  "mcp_call",
]);

export type McpRefreshState = "stored" | "refreshed" | "failed";

export interface McpListServer {
  readonly slug: string;
  readonly serverId: number | null;
  readonly name: string;
  readonly tools: readonly string[];
  readonly pending: readonly string[];
  readonly pendingCount: number;
  readonly refresh: McpRefreshState;
}

export interface McpListPreview {
  readonly kind: "mcpList";
  readonly servers: readonly McpListServer[];
  readonly toolCount: number;
  readonly pendingCount: number;
}

export interface McpCallPreview {
  readonly kind: "mcpCall";
  readonly server: string | null;
  readonly serverName: string | null;
  readonly serverId: number | null;
  readonly tool: string | null;
  readonly isError: boolean;
  /** The call was refused because the tool waits for the person's approval. */
  readonly pending: boolean;
  readonly text: string;
  readonly textTruncated: boolean;
  readonly omittedCount: number;
  readonly links: readonly string[];
}

function stringList(value: unknown): string[] {
  return Array.isArray(value)
    ? value.flatMap((item) => (typeof item === "string" ? [item] : []))
    : [];
}

function positiveInteger(value: unknown): number | null {
  const number = numberValue(value);
  return number !== null && Number.isInteger(number) && number > 0
    ? number
    : null;
}

function refreshState(value: unknown): McpRefreshState {
  return value === "refreshed" || value === "failed" ? value : "stored";
}

function readServer(value: unknown): McpListServer | null {
  if (!isRecord(value)) {
    return null;
  }
  const slug = stringValue(value.id);
  if (!slug) {
    return null;
  }
  const pending = stringList(value.pending);
  return {
    slug,
    serverId: positiveInteger(value.server_id),
    name: stringValue(value.name) ?? slug,
    tools: stringList(value.tools),
    pending,
    pendingCount: Math.max(
      positiveInteger(value.pending_count) ?? 0,
      pending.length,
    ),
    refresh: refreshState(value.refresh),
  };
}

/** Return the MCP preview of one result, or null when the data is not one. */
export function buildMcpPreview(
  data: JsonRecord,
): McpListPreview | McpCallPreview | null {
  if (Array.isArray(data.mcp_servers)) {
    const servers = data.mcp_servers.flatMap((item) => {
      const server = readServer(item);
      return server ? [server] : [];
    });
    return {
      kind: "mcpList",
      servers,
      toolCount:
        numberValue(data.tool_count) ??
        servers.reduce((total, server) => total + server.tools.length, 0),
      pendingCount: servers.reduce(
        (total, server) => total + server.pendingCount,
        0,
      ),
    };
  }
  const server = stringValue(data.mcp_server);
  if (!server) {
    return null;
  }
  const pending = data.mcp_pending === true;
  const tool = stringValue(data.mcp_tool);
  // An old `mcp_tools(tool=X)` result read one tool's definition: it carries
  // the server and tool but no call outcome, so it is a one-tool listing.
  if (
    !pending &&
    data.mcp_mode !== "call" &&
    typeof data.mcp_is_error !== "boolean" &&
    tool
  ) {
    return {
      kind: "mcpList",
      servers: [
        {
          slug: server,
          serverId: positiveInteger(data.mcp_server_id),
          name: stringValue(data.mcp_server_name) ?? server,
          tools: [tool],
          pending: [],
          pendingCount: 0,
          refresh: "stored",
        },
      ],
      toolCount: 1,
      pendingCount: 0,
    };
  }
  return {
    kind: "mcpCall",
    server,
    serverName: stringValue(data.mcp_server_name),
    serverId: positiveInteger(data.mcp_server_id),
    tool: stringValue(data.mcp_tool),
    isError: data.mcp_is_error === true || pending,
    pending,
    text: stringValue(data.mcp_text_preview) ?? "",
    textTruncated: data.mcp_text_truncated === true,
    omittedCount: positiveInteger(data.mcp_omitted_count) ?? 0,
    links: stringList(data.mcp_links),
  };
}

/** The MCP Library page of one server, or the Library itself. */
export function mcpServerPath(serverId: number | null): string {
  return serverId === null ? "/mcp" : `/mcp/${serverId}`;
}
