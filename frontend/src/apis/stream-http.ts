/**
 * HTTP helpers shared by the fetch-based SSE streams (ingestion progress and
 * URL downloads): abort detection and the `ApiError` read from a failed
 * response, which also dispatches the unauthorized event on a lost session.
 */
import { ApiError } from "./fetch-client";
import { getActiveLocale, translate } from "../app/i18n/translate";

type UnknownRecord = Record<string, unknown>;

function isRecord(value: unknown): value is UnknownRecord {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function stringValue(value: unknown): string | null {
  return typeof value === "string" && value.length > 0 ? value : null;
}

/** True when a fetch or body read failed because its signal aborted. */
export function isAbortError(error: unknown): boolean {
  return (
    (typeof DOMException !== "undefined" &&
      error instanceof DOMException &&
      error.name === "AbortError") ||
    (error instanceof Error && error.name === "AbortError")
  );
}

/** Read enough of a failed response to keep FastAPI's stable error shape. */
export async function readStreamFailure(response: Response): Promise<ApiError> {
  let payload: unknown = null;
  try {
    const text = await response.text();
    if (text.length > 0) {
      payload = JSON.parse(text) as unknown;
    }
  } catch {
    payload = null;
  }

  const code = (isRecord(payload) ? stringValue(payload.error) : null) ?? "http_error";
  const sessionFailure =
    response.status === 401 &&
    (code === "authentication_required" || code === "unauthorized");
  if (
    typeof window !== "undefined" &&
    (sessionFailure || code === "account_disabled")
  ) {
    window.dispatchEvent(new Event("apsor-archive:unauthorized"));
  }

  const detail =
    (isRecord(payload) ? stringValue(payload.detail) : null) ??
    (isRecord(payload) ? stringValue(payload.error) : null) ??
    (response.statusText ||
      translate(getActiveLocale(), "core.errors.generic"));
  return new ApiError(response.status, code, detail, payload);
}

/** The `ApiError` of a fetch that never reached the server. */
export function networkError(): ApiError {
  return new ApiError(
    0,
    "network_error",
    translate(getActiveLocale(), "core.errors.network_error"),
    null,
  );
}
