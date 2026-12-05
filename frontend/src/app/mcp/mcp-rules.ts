/**
 * Pure MCP Library rules: stable error codes mapped to copy keys, and the
 * per-tool permission rules the backend also enforces.
 */
import type { TranslationKey } from "../i18n";

/** Every stable MCP error code that has its own friendly copy. */
export const MCP_ERROR_CODES = [
  "mcp_auth_failed",
  "mcp_unreachable",
  "mcp_timeout",
  "mcp_not_mcp",
  "mcp_blocked_address",
  "mcp_tls_error",
  "mcp_redirect_not_allowed",
  "mcp_protocol_unsupported",
  "mcp_tools_unsupported",
  "mcp_too_large",
  "mcp_stdio_not_allowed",
  "mcp_transport_unsupported",
  "mcp_placeholder_unfilled",
  "mcp_json_invalid",
  "mcp_url_invalid",
  "mcp_https_required",
  "mcp_header_invalid",
  "mcp_protocol_error",
  "mcp_too_many_servers",
  "mcp_server_not_found",
  "mcp_permission_invalid",
  "mcp_rate_limited",
  "mcp_lan_host_invalid",
  "mcp_lan_host_exists",
  "mcp_tool_changed",
  "mcp_server_changed",
] as const;

export type McpErrorCode = (typeof MCP_ERROR_CODES)[number];

export interface McpErrorCopy {
  readonly title: TranslationKey;
  readonly hint: TranslationKey;
}

function isKnown(code: string): code is McpErrorCode {
  return (MCP_ERROR_CODES as readonly string[]).includes(code);
}

/** Title and hint keys for a code; an unknown code uses the generic copy. */
export function mcpErrorCopy(code: string | null | undefined): McpErrorCopy {
  const known = code && isKnown(code) ? code : "unknown";
  return {
    title: `mcp.errors.${known}.title` as TranslationKey,
    hint: `mcp.errors.${known}.hint` as TranslationKey,
  };
}

export type Permission = "allow" | "ask" | "off";

export interface ToolFacts {
  readonly read_only: boolean;
  readonly permission: Permission;
}

/** Allow is offered for read-only tools, or for any tool once the server's
 * "ask before tools that change things" switch is off. */
export function allowAvailable(readOnly: boolean, askBeforeChanges: boolean): boolean {
  return readOnly || !askBeforeChanges;
}

/** The permission a call actually gets: the switch forces Ask on changing tools. */
export function effectivePermission(tool: ToolFacts, askBeforeChanges: boolean): Permission {
  if (tool.permission === "off") return "off";
  if (tool.permission === "allow" && allowAvailable(tool.read_only, askBeforeChanges)) {
    return "allow";
  }
  return "ask";
}

/** The permission a newly listed tool starts with. */
export function defaultPermission(readOnly: boolean): Permission {
  return readOnly ? "allow" : "ask";
}

export type ServerHealth = "ok" | "error" | "disabled" | "unknown";

/** A list row's status: disabled wins, then the last test result. */
export function serverHealth(server: {
  readonly enabled: boolean;
  readonly last_test_status: string | null | undefined;
}): ServerHealth {
  if (!server.enabled) return "disabled";
  if (server.last_test_status === "ok") return "ok";
  if (server.last_test_status === "error") return "error";
  return "unknown";
}

/** Show the tool filter only when the list is long enough to need it. */
export const TOOL_FILTER_THRESHOLD = 8;

export function filterTools<T extends { readonly name: string; readonly description: string; readonly title?: string | null }>(
  tools: readonly T[],
  query: string,
): readonly T[] {
  const terms = query.toLowerCase().split(/\s+/).filter(Boolean);
  if (terms.length === 0) return tools;
  return tools.filter((tool) => {
    const haystack = `${tool.name} ${tool.title ?? ""} ${tool.description}`.toLowerCase();
    return terms.every((term) => haystack.includes(term));
  });
}
