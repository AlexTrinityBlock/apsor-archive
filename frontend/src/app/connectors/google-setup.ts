/**
 * Pure rules of the Connectors page and the root's Google setup wizard: the
 * redirect URI this browser would register, the https precheck, the Cloud
 * Console deep links, the scopes to add, which state the Google card is in,
 * and the copy for each stable error code.
 */
import type {
  ConnectorConnectionSchema,
  ConnectorListSchema,
  GoogleClientSchema,
} from "../generated-apis-types/schemas";
import type { TranslationKey } from "../i18n";

/** Must match the backend's `CALLBACK_PATH`. */
export const GOOGLE_CALLBACK_PATH = "/api/v1/connectors/google/callback";

const LOOPBACK_HOSTS: ReadonlySet<string> = new Set([
  "localhost",
  "127.0.0.1",
  "::1",
  "[::1]",
]);

/** The Cloud Console pages the wizard links to, in the order they are used. */
export const GOOGLE_CONSOLE_LINKS = {
  createProject: "https://console.cloud.google.com/projectcreate",
  gmailApi: "https://console.cloud.google.com/apis/library/gmail.googleapis.com",
  calendarApi: "https://console.cloud.google.com/apis/library/calendar-json.googleapis.com",
  peopleApi: "https://console.cloud.google.com/apis/library/people.googleapis.com",
  branding: "https://console.cloud.google.com/auth/branding",
  audience: "https://console.cloud.google.com/auth/audience",
  dataAccess: "https://console.cloud.google.com/auth/scopes",
  clients: "https://console.cloud.google.com/auth/clients",
} as const;

/** The scopes the consent screen needs, exactly as linking requests them. */
export const GOOGLE_SCOPES = [
  "openid",
  "email",
  "https://www.googleapis.com/auth/gmail.modify",
  "https://www.googleapis.com/auth/calendar.events",
  "https://www.googleapis.com/auth/contacts",
] as const;

/** The redirect URI for this deployment, from the origin the root is using. */
export function googleRedirectUri(origin: string): string {
  let base = origin;
  while (base.endsWith("/")) {
    base = base.slice(0, -1);
  }
  return `${base}${GOOGLE_CALLBACK_PATH}`;
}

export function isLoopbackHost(hostname: string): boolean {
  return LOOPBACK_HOSTS.has(hostname.toLowerCase());
}

/**
 * Google refuses a plain-http redirect URI except on a loopback host, so the
 * wizard blocks setup from such a page before the root wastes a trip to the
 * Console.
 */
export function needsHttps(protocol: string, hostname: string): boolean {
  return protocol !== "https:" && !isLoopbackHost(hostname);
}

export type GoogleCardState =
  /** No usable OAuth client: root has not set it up, or turned it off. */
  | "unconfigured"
  /** Ready to link this account. */
  | "ready"
  /** Linked and working. */
  | "linked"
  /** Linked, but Google stopped accepting the connection. */
  | "error";

/** The account's Google connection, if it has one. */
export function googleConnection(
  list: ConnectorListSchema | undefined,
): ConnectorConnectionSchema | null {
  return list?.connections.find((item) => item.provider === "google") ?? null;
}

/**
 * Which state the Google card shows. A linked account stays visible even
 * when the client is gone, so the person can still disconnect it.
 */
export function googleCardState(list: ConnectorListSchema | undefined): GoogleCardState {
  const connection = googleConnection(list);
  if (connection !== null) {
    return connection.status === "error" ? "error" : "linked";
  }
  return list?.google_configured ? "ready" : "unconfigured";
}

/**
 * A working connection made before Google Contacts was asked for
 * (archive-tools-v47): Gmail and Calendar keep working, and reconnecting
 * grants Contacts as well.
 */
export function needsContactsReconnect(connection: ConnectorConnectionSchema): boolean {
  return connection.status === "active" && !connection.contacts_enabled;
}

/** Whether root's stored client exists but is switched off. */
export function clientTurnedOff(client: GoogleClientSchema | undefined): boolean {
  return client?.configured === true && client.enabled === false;
}

/** Why a stored connection stopped working, in plain words. */
const CONNECTION_ERROR_KEYS: Readonly<Record<string, TranslationKey>> = {
  google_token_revoked: "connectors.google.reason.google_token_revoked",
  google_reconnect_needed: "connectors.google.reason.google_reconnect_needed",
  google_scope_missing: "connectors.google.reason.google_scope_missing",
};

export function connectionErrorKey(code: string | null): TranslationKey {
  return code !== null && Object.hasOwn(CONNECTION_ERROR_KEYS, code)
    ? CONNECTION_ERROR_KEYS[code]
    : "connectors.google.reason.unknown";
}

/** Errors the save, link, and remove calls can answer with. */
const ACTION_ERROR_KEYS: Readonly<Record<string, TranslationKey>> = {
  google_client_test_failed: "connectors.errors.google_client_test_failed",
  google_redirect_uri_invalid: "connectors.errors.google_redirect_uri_invalid",
  google_client_secret_required: "connectors.errors.google_client_secret_required",
  google_unreachable: "connectors.errors.google_unreachable",
  google_not_configured: "connectors.errors.google_not_configured",
  google_link_impersonation_forbidden: "connectors.errors.google_link_impersonation_forbidden",
  google_not_connected: "connectors.errors.google_not_connected",
  invalid_request: "connectors.errors.invalid_request",
};

export function actionErrorKey(code: string | null | undefined): TranslationKey {
  return code && Object.hasOwn(ACTION_ERROR_KEYS, code)
    ? ACTION_ERROR_KEYS[code]
    : "connectors.errors.unknown";
}

/** A client id as Google issues it: letters, digits, dots, dashes, underscores. */
export function isPlausibleClientId(value: string): boolean {
  return /^[A-Za-z0-9._-]{1,256}$/.test(value.trim());
}
