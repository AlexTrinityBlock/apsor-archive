/**
 * Pure rules for a conversation that no longer opens.
 *
 * Only "not found" moves the reader: the backend answers `404
 * agent_conversation_not_found` for a deleted conversation and for another
 * account's id (row-level security hides it), and a `403` is treated the
 * same way. Every other failure (network, timeout, 5xx) keeps the error
 * state with "Try again" and the saved resume pointer. An archived
 * conversation is not missing: it opens read-only.
 */
import { ApiError } from "../../apis/fetch-client";
import type { TranslationKey } from "../i18n";

/** What the page does with a failed conversation read. */
export type MissingConversationAction = "new" | "not-found-screen" | "error";

/** Whether a read failed because the conversation is gone or not ours. */
export function isConversationMissing(error: unknown): boolean {
  return error instanceof ApiError && (error.status === 404 || error.status === 403);
}

export interface MissingConversationContext {
  /** `/chat` resumed the saved conversation (route state `resumed: true`). */
  readonly resumed: boolean;
  /** This page already showed the conversation, so it vanished while open. */
  readonly seen: boolean;
}

/**
 * A missing conversation the reader did not ask for by name (an automatic
 * resume, or one deleted while open) starts a new conversation; one opened
 * explicitly (a link, a bookmark, the rail) shows the not-found state.
 */
export function notFoundNavigation(
  error: unknown,
  context: MissingConversationContext,
): MissingConversationAction {
  if (!isConversationMissing(error)) {
    return "error";
  }
  return context.resumed || context.seen ? "new" : "not-found-screen";
}

/**
 * Whether `/chat` must forget the saved conversation: only when it is gone,
 * so a transient failure still resumes it next time.
 */
export function clearsSavedConversation(
  action: MissingConversationAction | null,
): boolean {
  return action === "new" || action === "not-found-screen";
}

/** The one toast shown when the page starts a new conversation instead. */
export function missingConversationToast(
  context: MissingConversationContext,
): TranslationKey {
  return context.seen
    ? "chat.page.deletedElsewhereToast"
    : "chat.page.resumeMissingToast";
}

/** Route state `/chat` sets when it resumes the saved conversation. */
export const RESUMED_ROUTE_STATE = { resumed: true } as const;

/** Whether the route state marks an automatic resume. */
export function isResumedRoute(state: unknown): boolean {
  return (
    typeof state === "object" &&
    state !== null &&
    (state as { resumed?: unknown }).resumed === true
  );
}

/**
 * Unsent composer text carried into the new conversation. It is not a route
 * `draft`, which `/chat` would send at once.
 */
export function readCarriedDraft(state: unknown): string {
  if (typeof state !== "object" || state === null) {
    return "";
  }
  const value = (state as { composerDraft?: unknown }).composerDraft;
  return typeof value === "string" ? value : "";
}

/** Route state for the new conversation, carrying any unsent text. */
export function newConversationState(
  draft: string,
): { readonly composerDraft: string } | null {
  return draft.trim().length > 0 ? { composerDraft: draft } : null;
}
