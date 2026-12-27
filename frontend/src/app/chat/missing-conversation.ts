/**
 * Pure rules for a conversation that no longer opens.
 *
 * Only "not found" moves the reader: the backend answers `404
 * agent_conversation_not_found` for a deleted conversation and for another
 * account's id (row-level security hides it), and a `403` is treated the
 * same way. Every other failure (network, timeout, 5xx) keeps the error
 * state with "Try again" and the saved resume pointer.
 *
 * An archived conversation is not missing, but it never opens either: the
 * UI has no conversation delete, and archiving is how a thread leaves the
 * desk. Whichever way the page meets one (a resume, a link, an archive on
 * another device or from the rail), it moves to the rail's first active
 * conversation, or starts a new one when there is none.
 */
import { ApiError } from "../../apis/fetch-client";
import type { AgentConversationSchema } from "../generated-apis-types/schemas";
import type { TranslationKey } from "../i18n";
import { latestConversation } from "./component/rail-conversations";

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

/** Whether a loaded conversation is archived (and so must not stay open). */
export function isConversationArchived(
  conversation: { readonly status: string } | null | undefined,
): boolean {
  return conversation?.status === "archived";
}

/** Where the page goes instead of an archived conversation. */
export type ArchivedConversationAction =
  /** The conversation list is still loading: keep the loading state. */
  | { readonly kind: "wait" }
  /** Replace the route with the rail's first active conversation. */
  | { readonly kind: "open"; readonly conversationId: number }
  /** No active conversation is left: start a new one. */
  | { readonly kind: "new" };

/**
 * The target for an archived conversation: the rail's first conversation,
 * never one this page already found archived (a stale list could otherwise
 * bounce between two archived threads), or a new conversation.
 */
export function archivedNavigation(input: {
  /** Every conversation this page found archived, the open one included. */
  readonly archivedIds: ReadonlySet<number>;
  /** The rail's polled active list, or undefined before it loads. */
  readonly rows: readonly AgentConversationSchema[] | undefined;
  readonly listLoading: boolean;
}): ArchivedConversationAction {
  if (input.rows === undefined) {
    return input.listLoading ? { kind: "wait" } : { kind: "new" };
  }
  const target = latestConversation(input.rows, input.archivedIds);
  return target === null
    ? { kind: "new" }
    : { kind: "open", conversationId: target.id };
}

/** The one toast shown when the page leaves an archived conversation. */
export const ARCHIVED_CONVERSATION_TOAST: TranslationKey =
  "chat.page.archivedMovedToast";

/**
 * The target conversation's draft once the archived one's unsent text is
 * carried into it. Neither text is lost: a target that already holds a draft
 * keeps it, followed by the carried text.
 */
export function mergeCarriedDraft(target: string, carried: string): string {
  if (carried.trim().length === 0) {
    return target;
  }
  if (target.trim().length === 0) {
    return carried;
  }
  return `${target}\n\n${carried}`;
}
