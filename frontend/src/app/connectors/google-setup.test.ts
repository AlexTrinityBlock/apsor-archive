// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";

import type { ConnectorListSchema } from "../generated-apis-types/schemas";
import {
  actionErrorKey,
  clientTurnedOff,
  connectionErrorKey,
  GOOGLE_CALLBACK_PATH,
  googleCardState,
  googleRedirectUri,
  isPlausibleClientId,
  needsContactsReconnect,
  needsHttps,
} from "./google-setup";

const connection = {
  provider: "google" as const,
  account_label: "person@example.com",
  scopes: ["openid", "email"],
  status: "active" as const,
  last_error_code: null,
  connected_at: "2026-12-19T10:00:00Z",
  gmail_enabled: true,
  calendar_enabled: true,
  contacts_enabled: true,
};

function list(partial: Partial<ConnectorListSchema>): ConnectorListSchema {
  return { google_configured: false, connections: [], ...partial };
}

describe("googleRedirectUri", () => {
  test("appends the fixed callback path to the origin", () => {
    expect(googleRedirectUri("https://archive.example.com")).toBe(
      "https://archive.example.com/api/v1/connectors/google/callback",
    );
    expect(googleRedirectUri("http://localhost:8080/")).toBe(
      `http://localhost:8080${GOOGLE_CALLBACK_PATH}`,
    );
  });
});

describe("needsHttps", () => {
  test("allows https anywhere and http only on loopback", () => {
    expect(needsHttps("https:", "archive.example.com")).toBe(false);
    expect(needsHttps("http:", "localhost")).toBe(false);
    expect(needsHttps("http:", "127.0.0.1")).toBe(false);
    expect(needsHttps("http:", "[::1]")).toBe(false);
    expect(needsHttps("http:", "LOCALHOST")).toBe(false);
    expect(needsHttps("http:", "nas")).toBe(true);
    expect(needsHttps("http:", "archive.local")).toBe(true);
  });
});

describe("googleCardState", () => {
  test("not set up, ready, linked, and needs reconnecting", () => {
    expect(googleCardState(undefined)).toBe("unconfigured");
    expect(googleCardState(list({}))).toBe("unconfigured");
    expect(googleCardState(list({ google_configured: true }))).toBe("ready");
    expect(
      googleCardState(list({ google_configured: true, connections: [connection] })),
    ).toBe("linked");
    expect(
      googleCardState(
        list({
          google_configured: true,
          connections: [{ ...connection, status: "error", last_error_code: "google_token_revoked" }],
        }),
      ),
    ).toBe("error");
  });

  test("a linked account stays visible after the client is removed", () => {
    expect(googleCardState(list({ connections: [connection] }))).toBe("linked");
  });
});

describe("clientTurnedOff", () => {
  test("only a stored, switched-off client counts", () => {
    expect(clientTurnedOff(undefined)).toBe(false);
    expect(clientTurnedOff({ configured: false })).toBe(false);
    expect(clientTurnedOff({ configured: true, enabled: true })).toBe(false);
    expect(clientTurnedOff({ configured: true, enabled: false })).toBe(true);
  });
});

describe("error copy", () => {
  test("save and link errors map to their own lines, others to the generic one", () => {
    expect(actionErrorKey("google_client_test_failed")).toBe(
      "connectors.errors.google_client_test_failed",
    );
    expect(actionErrorKey("google_redirect_uri_invalid")).toBe(
      "connectors.errors.google_redirect_uri_invalid",
    );
    expect(actionErrorKey("google_client_secret_required")).toBe(
      "connectors.errors.google_client_secret_required",
    );
    expect(actionErrorKey("constructor")).toBe("connectors.errors.unknown");
    expect(actionErrorKey(null)).toBe("connectors.errors.unknown");
  });

  test("a broken connection explains its stored reason", () => {
    expect(connectionErrorKey("google_token_revoked")).toBe(
      "connectors.google.reason.google_token_revoked",
    );
    expect(connectionErrorKey("something_else")).toBe("connectors.google.reason.unknown");
    expect(connectionErrorKey(null)).toBe("connectors.google.reason.unknown");
  });
});

describe("isPlausibleClientId", () => {
  test("accepts Google's client id alphabet only", () => {
    expect(isPlausibleClientId("1234-abc.apps.googleusercontent.com")).toBe(true);
    expect(isPlausibleClientId("bad id")).toBe(false);
    expect(isPlausibleClientId("")).toBe(false);
  });
});

describe("needsContactsReconnect", () => {
  test("only a working connection without the contacts scope asks to reconnect", () => {
    expect(needsContactsReconnect(connection)).toBe(false);
    expect(needsContactsReconnect({ ...connection, contacts_enabled: false })).toBe(true);
    expect(
      needsContactsReconnect({ ...connection, contacts_enabled: false, status: "error" }),
    ).toBe(false);
  });
});
