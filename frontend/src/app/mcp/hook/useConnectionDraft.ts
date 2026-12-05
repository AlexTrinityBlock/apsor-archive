import { useMemo, useState } from "react";

import type {
  McpConnectionInputSchema,
  McpConnectionInputSchemaAuthKind,
  McpServerDetailSchema,
} from "../../generated-apis-types/schemas";
import { displayUrl, entryReady, parseMcpConfig, type PreviewEntry } from "../mcp-config";

export type InputMode = "paste" | "form";
export type AuthKind = McpConnectionInputSchemaAuthKind;

export const DEFAULT_API_KEY_HEADER = "X-API-Key";

export interface HeaderRow {
  readonly id: number;
  readonly name: string;
  readonly value: string;
}

function initialHeaders(server: McpServerDetailSchema | undefined): HeaderRow[] {
  if (server?.auth_kind !== "custom") return [{ id: 1, name: "", value: "" }];
  return server.header_names.map((name, index) => ({ id: index + 1, name, value: "" }));
}

function initialApiKeyHeader(server: McpServerDetailSchema | undefined): string {
  if (server?.auth_kind !== "api_key_header") return DEFAULT_API_KEY_HEADER;
  return server.header_names[0] ?? DEFAULT_API_KEY_HEADER;
}

function customHeaders(rows: readonly HeaderRow[]) {
  return rows
    .filter((row) => row.name.trim() !== "")
    .map((row) => ({ name: row.name.trim(), value: row.value }));
}

function formReady(
  url: string,
  authKind: AuthKind,
  token: string,
  apiKeyHeader: string,
  keptKey: boolean,
): boolean {
  if (url.trim() === "") return false;
  const hasSecret = token.trim() !== "" || keptKey;
  if (authKind === "bearer") return hasSecret;
  if (authKind === "api_key_header") return apiKeyHeader.trim() !== "" && hasSecret;
  return true;
}

/**
 * Everything typed into the add/edit dialog, and the request body it makes.
 * Secrets live only in this component state and are never cached elsewhere.
 */
export function useConnectionDraft(server: McpServerDetailSchema | undefined) {
  const editing = server !== undefined;
  const [mode, setMode] = useState<InputMode>(editing ? "form" : "paste");

  const [pasteText, setPasteText] = useState("");
  const [entryName, setEntryName] = useState<string | null>(null);
  const [placeholders, setPlaceholders] = useState<Record<string, string>>({});

  const [name, setName] = useState(server?.display_name ?? "");
  const [url, setUrl] = useState(server?.url ?? "");
  const [authKind, setAuthKind] = useState<AuthKind>(server?.auth_kind ?? "none");
  const [token, setToken] = useState("");
  const [apiKeyHeader, setApiKeyHeader] = useState(() => initialApiKeyHeader(server));
  const [headers, setHeaders] = useState<HeaderRow[]>(() => initialHeaders(server));

  const parsed = useMemo(() => parseMcpConfig(pasteText), [pasteText]);
  const entries: readonly PreviewEntry[] = parsed.ok ? parsed.entries : [];
  const selected =
    entries.find((entry) => entry.name === entryName && entry.status === "ok") ??
    entries.find((entry) => entry.status === "ok") ??
    null;

  /** The stored key is kept when the sign-in kind is unchanged and the field is blank. */
  const keptHint =
    editing && server.key_hint && server.auth_kind === authKind ? server.key_hint : null;

  const payload = useMemo<McpConnectionInputSchema>(() => {
    if (mode === "paste" && selected !== null) {
      return {
        config_json: pasteText,
        config_entry: selected.name,
        placeholder_values: Object.fromEntries(
          selected.placeholderHeaders.map((header) => [header, placeholders[header] ?? ""]),
        ),
      };
    }
    const secretKind = authKind === "bearer" || authKind === "api_key_header";
    return {
      display_name: name.trim() || null,
      url: url.trim(),
      auth_kind: authKind,
      token: secretKind ? token : null,
      api_key_header: authKind === "api_key_header" ? apiKeyHeader.trim() : null,
      headers: authKind === "custom" ? customHeaders(headers) : [],
    };
  }, [mode, selected, pasteText, placeholders, name, url, authKind, token, apiKeyHeader, headers]);

  const canTest =
    mode === "paste"
      ? selected !== null && entryReady(selected, placeholders)
      : formReady(url, authKind, token, apiKeyHeader, keptHint !== null);

  const label = mode === "paste" ? (selected?.name ?? "") : name.trim() || displayUrl(url.trim());

  return {
    editing,
    mode,
    setMode,
    paste: {
      text: pasteText,
      setText: setPasteText,
      parsed,
      entries,
      selected,
      select: setEntryName,
      placeholders,
      setPlaceholder: (header: string, value: string) =>
        setPlaceholders((current) => ({ ...current, [header]: value })),
    },
    form: {
      name,
      setName,
      url,
      setUrl,
      authKind,
      setAuthKind,
      token,
      setToken,
      apiKeyHeader,
      setApiKeyHeader,
      headers,
      setHeaders,
      keptHint,
    },
    payload,
    payloadKey: JSON.stringify(payload),
    canTest,
    label,
  };
}

export type ConnectionDraft = ReturnType<typeof useConnectionDraft>;
