/**
 * Client-side preview of a pasted MCP configuration (`.mcp.json`).
 *
 * It mirrors the backend parser so the dialog can show which servers a paste
 * contains before anything is sent. It never runs anything: a `command`
 * entry (a local stdio server) is only labelled as unsupported, and `${VAR}`
 * or `<token>` placeholders become fields the person fills in. The backend
 * parses and validates the same text again; this preview is a convenience.
 */

export const CONFIG_MAX_CHARS = 65_536;
export const MAX_ENTRIES = 20;

export type EntryStatus =
  | "ok"
  | "stdio"
  | "sse"
  | "ws"
  | "unsupported"
  | "missing_url";

export interface PreviewEntry {
  readonly name: string;
  readonly status: EntryStatus;
  readonly url: string | null;
  /** Header names only; values never leave the textarea through this preview. */
  readonly headerNames: readonly string[];
  /** Header names whose value is still a placeholder the person must fill. */
  readonly placeholderHeaders: readonly string[];
}

export type ParseOutcome =
  | { readonly ok: true; readonly entries: readonly PreviewEntry[] }
  | {
      readonly ok: false;
      readonly reason: "empty" | "too_long" | "invalid_json" | "not_object" | "no_servers";
      readonly line: number | null;
    };

const URL_KEYS = ["url", "serverUrl", "httpUrl"] as const;
const STDIO_KEYS = ["command", "args", "env", "cwd", "envFile"] as const;
const HTTP_TYPES = new Set([
  "http",
  "streamable-http",
  "streamable_http",
  "streamablehttp",
]);
const PLACEHOLDER = /\$\{[^}]*\}|<[A-Za-z0-9 _.:-]{1,64}>/;

/** True when a value still carries `${VAR}` or `<token>` style placeholder text. */
export function hasPlaceholder(value: string): boolean {
  return PLACEHOLDER.test(value);
}

/** Remove `//` and block comments and trailing commas outside strings (JSONC). */
export function stripJsonComments(text: string): string {
  let out = "";
  let index = 0;
  let inString = false;
  while (index < text.length) {
    const char = text[index];
    if (inString) {
      out += char;
      if (char === "\\" && index + 1 < text.length) {
        out += text[index + 1];
        index += 2;
        continue;
      }
      if (char === '"') inString = false;
      index += 1;
      continue;
    }
    if (char === '"') {
      inString = true;
      out += char;
      index += 1;
      continue;
    }
    if (text.startsWith("//", index)) {
      const end = text.indexOf("\n", index);
      index = end < 0 ? text.length : end;
      continue;
    }
    if (text.startsWith("/*", index)) {
      const end = text.indexOf("*/", index + 2);
      const stop = end < 0 ? text.length : end + 2;
      // Keep the line breaks so a JSON error still reports the right line.
      out += "\n".repeat(text.slice(index, stop).split("\n").length - 1);
      index = stop;
      continue;
    }
    out += char;
    index += 1;
  }
  return stripTrailingCommas(out);
}

function stripTrailingCommas(text: string): string {
  let out = "";
  let inString = false;
  for (let index = 0; index < text.length; index += 1) {
    const char = text[index];
    if (inString) {
      out += char;
      if (char === "\\" && index + 1 < text.length) {
        out += text[index + 1];
        index += 1;
      } else if (char === '"') {
        inString = false;
      }
      continue;
    }
    if (char === '"') {
      inString = true;
    } else if (char === ",") {
      let look = index + 1;
      while (look < text.length && " \t\r\n".includes(text[look])) look += 1;
      if (look < text.length && (text[look] === "}" || text[look] === "]")) {
        continue;
      }
    }
    out += char;
  }
  return out;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

/** The 1-based line of a JSON.parse failure, when the engine reports a position. */
export function errorLine(text: string, error: unknown): number | null {
  const message = error instanceof Error ? error.message : "";
  const lineMatch = /line (\d+)/i.exec(message);
  if (lineMatch) return Number(lineMatch[1]);
  const positionMatch = /position (\d+)/i.exec(message);
  if (positionMatch) {
    const position = Number(positionMatch[1]);
    return text.slice(0, position).split("\n").length;
  }
  return null;
}

function parseEntry(rawName: string, value: unknown): PreviewEntry {
  const name = rawName.trim().slice(0, 80) || "server";
  const empty = { name, url: null, headerNames: [], placeholderHeaders: [] };
  if (!isRecord(value)) return { ...empty, status: "unsupported" };
  if (STDIO_KEYS.some((key) => key in value)) return { ...empty, status: "stdio" };
  const rawType = value.type ?? value.transport;
  const kind = typeof rawType === "string" ? rawType.trim().toLowerCase() : null;
  if (kind === "stdio") return { ...empty, status: "stdio" };
  if (kind === "sse") return { ...empty, status: "sse" };
  if (kind === "ws" || kind === "websocket") return { ...empty, status: "ws" };
  if (kind !== null && !HTTP_TYPES.has(kind)) return { ...empty, status: "unsupported" };
  const urlKey = URL_KEYS.find((key) => typeof value[key] === "string");
  const headerNames: string[] = [];
  const placeholderHeaders: string[] = [];
  if (isRecord(value.headers)) {
    for (const [header, headerValue] of Object.entries(value.headers)) {
      if (
        typeof headerValue === "string" ||
        typeof headerValue === "number"
      ) {
        headerNames.push(header);
        if (hasPlaceholder(String(headerValue))) placeholderHeaders.push(header);
      }
    }
  }
  if (urlKey === undefined) return { ...empty, status: "missing_url", headerNames };
  return {
    name,
    status: "ok",
    url: String(value[urlKey]).trim(),
    headerNames,
    placeholderHeaders,
  };
}

/** Parse Claude Code / Cursor (`mcpServers`), VS Code (`servers`), or one server object. */
export function parseMcpConfig(text: string): ParseOutcome {
  if (!text.trim()) return { ok: false, reason: "empty", line: null };
  if (text.length > CONFIG_MAX_CHARS) return { ok: false, reason: "too_long", line: null };
  const cleaned = stripJsonComments(text);
  let document: unknown;
  try {
    document = JSON.parse(cleaned);
  } catch (error) {
    return { ok: false, reason: "invalid_json", line: errorLine(cleaned, error) };
  }
  if (!isRecord(document)) return { ok: false, reason: "not_object", line: null };
  let container: unknown = document.mcpServers ?? document.servers;
  if (container === undefined) {
    const single = [...URL_KEYS, "command", "type"].some((key) => key in document);
    if (!single) return { ok: false, reason: "no_servers", line: null };
    const named = typeof document.name === "string" && document.name.trim() ? document.name : "server";
    container = { [named]: document };
  }
  if (!isRecord(container) || Object.keys(container).length === 0) {
    return { ok: false, reason: "no_servers", line: null };
  }
  const entries = Object.entries(container)
    .slice(0, MAX_ENTRIES)
    .map(([name, value]) => parseEntry(name, value));
  return { ok: true, entries };
}

/** Whether an entry can be tested: remote HTTP with every placeholder filled. */
export function entryReady(
  entry: PreviewEntry,
  filled: Readonly<Record<string, string>>,
): boolean {
  if (entry.status !== "ok" || entry.url === null || hasPlaceholder(entry.url)) {
    return false;
  }
  return entry.placeholderHeaders.every((header) => (filled[header] ?? "").trim() !== "");
}

/** Host and path for display; the query string and credentials are never shown. */
export function displayUrl(raw: string): string {
  try {
    const url = new URL(raw);
    const path = url.pathname === "/" ? "" : url.pathname;
    return `${url.host}${path}`;
  } catch {
    return raw.split(/[?#]/, 1)[0] ?? raw;
  }
}
