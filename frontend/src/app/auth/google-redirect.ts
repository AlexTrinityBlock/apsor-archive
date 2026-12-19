/**
 * The notices Google's OAuth callback leaves in the URL.
 *
 * The backend's callback always redirects to a fixed page: `/connectors`
 * after linking, `/login` after a failed sign-in, `/` after a good one. It
 * adds `?google=linked`, `?google=not_linked`, or `?google=error&code=…`,
 * where the code comes from a server-side allowlist. The sign-in screen and
 * the Connectors page read the notice once, show it in plain words, and
 * remove the query with `history.replaceState` so a reload does not repeat it.
 */
import type { TranslationKey } from "../i18n";

export type GoogleRedirectNotice =
  | { readonly kind: "linked" }
  | { readonly kind: "not_linked" }
  | { readonly kind: "error"; readonly code: string };

/** Every code the callback may put in a redirect, mapped to its copy. */
const GOOGLE_REDIRECT_ERROR_KEYS: Readonly<Record<string, TranslationKey>> = {
  google_state_invalid: "connectors.redirect.google_state_invalid",
  google_access_denied: "connectors.redirect.google_access_denied",
  google_exchange_failed: "connectors.redirect.google_exchange_failed",
  google_id_token_invalid: "connectors.redirect.google_id_token_invalid",
  google_account_in_use: "connectors.redirect.google_account_in_use",
  google_account_disabled: "connectors.redirect.google_account_disabled",
  google_root_password_only: "connectors.redirect.google_root_password_only",
  google_session_mismatch: "connectors.redirect.google_session_mismatch",
  google_no_refresh_token: "connectors.redirect.google_no_refresh_token",
  google_not_configured: "connectors.redirect.google_not_configured",
  google_sign_in_throttled: "connectors.redirect.google_sign_in_throttled",
  google_unreachable: "connectors.redirect.google_unreachable",
  google_not_linked: "connectors.redirect.notLinked",
};

/** Read the callback notice from a `location.search` string, if any. */
export function readGoogleRedirect(search: string): GoogleRedirectNotice | null {
  const params = new URLSearchParams(search);
  const value = params.get("google");
  if (value === "linked") return { kind: "linked" };
  if (value === "not_linked") return { kind: "not_linked" };
  if (value === "error") return { kind: "error", code: params.get("code") ?? "" };
  return null;
}

/** The copy for a callback error code; unknown codes get the generic line. */
export function googleRedirectErrorKey(code: string): TranslationKey {
  return Object.hasOwn(GOOGLE_REDIRECT_ERROR_KEYS, code)
    ? GOOGLE_REDIRECT_ERROR_KEYS[code]
    : "connectors.redirect.unknown";
}

/** The copy for any notice. */
export function googleRedirectKey(notice: GoogleRedirectNotice): TranslationKey {
  if (notice.kind === "linked") return "connectors.redirect.linked";
  if (notice.kind === "not_linked") return "connectors.redirect.notLinked";
  return googleRedirectErrorKey(notice.code);
}

/** The same search string without the callback's `google` and `code` params. */
export function withoutGoogleRedirect(search: string): string {
  const params = new URLSearchParams(search);
  params.delete("google");
  params.delete("code");
  const rest = params.toString();
  return rest ? `?${rest}` : "";
}

/**
 * Drop the callback params from the address bar without a navigation. The
 * history entry's state is kept so the router's own bookkeeping survives.
 */
export function clearGoogleRedirect(): void {
  const { pathname, search, hash } = window.location;
  const next = withoutGoogleRedirect(search);
  if (next === search) return;
  window.history.replaceState(window.history.state, "", `${pathname}${next}${hash}`);
}
