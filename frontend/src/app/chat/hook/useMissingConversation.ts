import { type RefObject, useEffect, useRef } from "react";
import { useLocation, useNavigate } from "react-router-dom";

import { useToast } from "../../component/Toast";
import type { AgentConversationSchema } from "../../generated-apis-types/schemas";
import { useI18n } from "../../i18n";
import {
  ARCHIVED_CONVERSATION_TOAST,
  archivedNavigation,
  clearsSavedConversation,
  isConversationArchived,
  isResumedRoute,
  type MissingConversationAction,
  missingConversationToast,
  newConversationState,
  notFoundNavigation,
  readCarriedDraft,
} from "../missing-conversation";
import { clearLastChatConversation } from "../session-storage";

interface MissingConversationInput {
  readonly conversationId: number | null;
  /** The open conversation's detail read. */
  readonly detail: {
    readonly isError: boolean;
    readonly error: unknown;
    readonly data?: { readonly id: number; readonly status: string } | null;
  };
  /** The open conversation's unsent composer text. */
  readonly draft: string;
  /** The rail's polled active conversation list. */
  readonly list: {
    readonly rows: readonly AgentConversationSchema[] | undefined;
    readonly loading: boolean;
  };
  /** Hands the unsent text to the conversation the page moves to. */
  readonly carryDraft: (conversationId: number, text: string) => void;
  /**
   * Conversations archived from this tab's rail: its toast (with Undo) has
   * already told the reader, so the page moves without a second one.
   */
  readonly archivedHere: RefObject<Set<number>>;
}

/** What the page shows for the open conversation while it moves away. */
export type ConversationRouteAction = MissingConversationAction | "archived";

/**
 * Decides what a failed or archived conversation read does, and does it.
 *
 * Only "not found" moves the reader. A resumed conversation that is gone, or
 * one deleted while open, clears the saved pointer and starts a new
 * conversation with one toast, carrying any unsent text; an explicit link
 * shows the not-found state. Other failures keep the error state and the
 * saved resume pointer. An archived conversation never stays open: the page
 * forgets the pointer and replaces the route with the rail's first active
 * conversation (or a new one), carrying unsent text. Returns the action, or
 * null while the read is fine.
 */
export function useMissingConversation({
  conversationId,
  detail,
  draft,
  list,
  carryDraft,
  archivedHere,
}: MissingConversationInput): ConversationRouteAction | null {
  const location = useLocation();
  const navigate = useNavigate();
  const toast = useToast();
  const { t } = useI18n();

  // Carried text already sits in the composer (the page reads it once);
  // drop it from the history entry so a reload or Back does not repeat it.
  const carriedDraft = readCarriedDraft(location.state).length > 0;
  useEffect(() => {
    if (carriedDraft) {
      navigate(location.pathname, { replace: true, state: null });
    }
  }, [carriedDraft, location.pathname, navigate]);

  const context = {
    resumed: isResumedRoute(location.state),
    seen: conversationId !== null && detail.data?.id === conversationId,
  };
  const missingAction =
    conversationId !== null && detail.isError
      ? notFoundNavigation(detail.error, context)
      : null;
  const toastKey =
    missingAction === "new" ? missingConversationToast(context) : null;
  const handled = useRef<number | null>(null);
  useEffect(() => {
    if (!clearsSavedConversation(missingAction)) {
      return;
    }
    // A missing conversation must not leave `/chat` redirecting back to it.
    clearLastChatConversation();
    if (
      toastKey === null ||
      conversationId === null ||
      handled.current === conversationId
    ) {
      return;
    }
    handled.current = conversationId;
    toast.info(t(toastKey));
    navigate("/chat", { replace: true, state: newConversationState(draft) });
  }, [missingAction, conversationId, draft, navigate, t, toast, toastKey]);

  // Every conversation this page found archived. None of them is ever a
  // target, so a stale list cannot bounce the page between two of them.
  const archivedIds = useRef<Set<number>>(new Set());
  const archived =
    conversationId !== null &&
    missingAction === null &&
    detail.data?.id === conversationId &&
    isConversationArchived(detail.data);
  const movedFrom = useRef<number | null>(null);
  useEffect(() => {
    if (!archived) {
      // Restored, or another conversation: a later archive moves again.
      movedFrom.current = null;
      return;
    }
    archivedIds.current.add(conversationId);
    // An archived conversation must not leave `/chat` redirecting back to it.
    clearLastChatConversation();
    const target = archivedNavigation({
      archivedIds: archivedIds.current,
      rows: list.rows,
      listLoading: list.loading,
    });
    if (target.kind === "wait" || movedFrom.current === conversationId) {
      return;
    }
    movedFrom.current = conversationId;
    if (!archivedHere.current.delete(conversationId)) {
      toast.info(t(ARCHIVED_CONVERSATION_TOAST));
    }
    if (target.kind === "new") {
      navigate("/chat", { replace: true, state: newConversationState(draft) });
      return;
    }
    carryDraft(target.conversationId, draft);
    navigate(`/chat/${target.conversationId}`, { replace: true });
  }, [
    archived,
    archivedHere,
    carryDraft,
    conversationId,
    draft,
    list.loading,
    list.rows,
    navigate,
    t,
    toast,
  ]);

  return missingAction ?? (archived ? "archived" : null);
}
