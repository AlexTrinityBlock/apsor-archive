// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";

import {
  googleRedirectErrorKey,
  googleRedirectKey,
  readGoogleRedirect,
  withoutGoogleRedirect,
} from "./google-redirect";

describe("readGoogleRedirect", () => {
  test("reads the callback's three outcomes", () => {
    expect(readGoogleRedirect("?google=linked")).toEqual({ kind: "linked" });
    expect(readGoogleRedirect("?google=not_linked")).toEqual({ kind: "not_linked" });
    expect(readGoogleRedirect("?google=error&code=google_access_denied")).toEqual({
      kind: "error",
      code: "google_access_denied",
    });
  });

  test("ignores a URL without a notice", () => {
    expect(readGoogleRedirect("")).toBeNull();
    expect(readGoogleRedirect("?tab=files")).toBeNull();
    expect(readGoogleRedirect("?google=something")).toBeNull();
  });

  test("an error without a code still shows the generic line", () => {
    const notice = readGoogleRedirect("?google=error");
    expect(notice).toEqual({ kind: "error", code: "" });
    expect(notice && googleRedirectKey(notice)).toBe("connectors.redirect.unknown");
  });
});

describe("googleRedirectErrorKey", () => {
  test("maps every documented callback code to its own copy", () => {
    for (const code of [
      "google_state_invalid",
      "google_access_denied",
      "google_exchange_failed",
      "google_id_token_invalid",
      "google_account_in_use",
      "google_account_disabled",
      "google_root_password_only",
      "google_session_mismatch",
      "google_no_refresh_token",
      "google_not_configured",
      "google_sign_in_throttled",
    ]) {
      expect(googleRedirectErrorKey(code)).toBe(`connectors.redirect.${code}`);
    }
  });

  test("unknown codes, including prototype names, fall back to the generic line", () => {
    expect(googleRedirectErrorKey("google_new_thing")).toBe("connectors.redirect.unknown");
    expect(googleRedirectErrorKey("toString")).toBe("connectors.redirect.unknown");
    expect(googleRedirectErrorKey("__proto__")).toBe("connectors.redirect.unknown");
  });

  test("linked and not-linked notices have their own lines", () => {
    expect(googleRedirectKey({ kind: "linked" })).toBe("connectors.redirect.linked");
    expect(googleRedirectKey({ kind: "not_linked" })).toBe("connectors.redirect.notLinked");
  });
});

describe("withoutGoogleRedirect", () => {
  test("drops only the callback params", () => {
    expect(withoutGoogleRedirect("?google=error&code=google_state_invalid")).toBe("");
    expect(withoutGoogleRedirect("?google=linked&tab=a")).toBe("?tab=a");
    expect(withoutGoogleRedirect("")).toBe("");
  });
});
