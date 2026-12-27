import { useEffect, useRef } from "react";
import { useLocation, useNavigate } from "react-router-dom";

import { useToast } from "../../component/Toast";
import { useI18n } from "../../i18n";
import {
  clearsSavedConversation,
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
    readonly data?: { readonly id: number } | null;
  };
  /** The open conversation's unsent composer text. */
  readonly draft: string;
}

/**
 * Decides what a failed conversation read does, and does it.
 *
 * Only "not found" moves the reader. A resumed conversation that is gone, or
 * one deleted while open, clears the saved pointer and starts a new
 * conversation with one toast, carrying any unsent text; an explicit link
 * shows the not-found state. Other failures keep the error state and the
 * saved resume pointer. Returns the action, or null while the read is fine.
 */
export function useMissingConversation({
  conversationId,
  detail,
  draft,
}: MissingConversationInput): MissingConversationAction | null {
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
  const action =
    conversationId !== null && detail.isError
      ? notFoundNavigation(detail.error, context)
      : null;
  const toastKey = action === "new" ? missingConversationToast(context) : null;
  const handled = useRef<number | null>(null);
  useEffect(() => {
    if (!clearsSavedConversation(action)) {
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
  }, [action, conversationId, draft, navigate, t, toast, toastKey]);

  return action;
}
