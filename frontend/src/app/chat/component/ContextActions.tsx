import { useEffect, useRef, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";

import { ApiError } from "../../../apis/fetch-client";
import { buttonClassName } from "../../component/Button";
import { Icon } from "../../component/Icon";
import { useToast } from "../../component/Toast";
import { useI18n, type Translate, translateApiError } from "../../i18n";
import { useClearAgentConversation } from "../../generated-apis-types/agent/agent";
import { invalidateConversation } from "../query";

interface ContextActionsProps {
  readonly conversationId: number | null;
  readonly streaming: boolean;
  /** A manual compaction is streaming in the transcript right now. */
  readonly compacting?: boolean;
  /**
   * Start a manual compaction. It streams through the chat's live turn, so
   * the compaction card shows its progress, Stop works, and the transcript
   * is refetched at the end.
   */
  readonly onCompact: (conversationId: number) => void;
  readonly archived: boolean;
  readonly disabled?: boolean;
  readonly className?: string;
}

function describeContextError(error: unknown, t: Translate): string {
  if (error instanceof ApiError) {
    if (error.code === "agent_conversation_busy") {
      return t("chat.contextActions.busy");
    }
    if (error.code === "agent_conversation_archived") {
      return t("chat.contextActions.archived");
    }
    return translateApiError(error, t, "chat.contextActions.fallback");
  }
  if (error instanceof Error && error.message.length > 0) {
    return error.message;
  }
  return t("chat.contextActions.fallback");
}

function shouldRefetch(error: unknown): boolean {
  return (
    error instanceof ApiError &&
    (error.status === 409 ||
      error.code === "agent_conversation_busy" ||
      error.code === "agent_conversation_archived")
  );
}

/**
 * Compact and clear controls for one conversation's active context.
 *
 * Compact is a single calm action: the agent writes itself a handoff note in
 * the transcript, and earlier turns stay readable. Clear asks for one inline
 * confirmation because it changes what the model sees, even though every
 * transcript entry stays readable.
 */
export function ContextActions({
  conversationId,
  streaming,
  compacting = false,
  onCompact,
  archived,
  disabled = false,
  className,
}: ContextActionsProps) {
  const toast = useToast();
  const queryClient = useQueryClient();
  const { t } = useI18n();
  const clearConversation = useClearAgentConversation();
  const [confirmingClear, setConfirmingClear] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const clearTriggerRef = useRef<HTMLButtonElement>(null);
  const cancelRef = useRef<HTMLButtonElement>(null);
  const restoreFocusRef = useRef(false);
  const inFlightRef = useRef(false);

  const contextBlocked =
    conversationId === null || archived || streaming || disabled;
  const pending = compacting || clearConversation.isPending;
  const blocked = contextBlocked || pending;

  useEffect(() => {
    if (confirmingClear) {
      cancelRef.current?.focus();
      return;
    }
    if (restoreFocusRef.current) {
      restoreFocusRef.current = false;
      clearTriggerRef.current?.focus();
    }
  }, [confirmingClear]);

  const cancelClear = () => {
    restoreFocusRef.current = true;
    setConfirmingClear(false);
  };

  const compact = () => {
    if (conversationId === null || blocked || inFlightRef.current) {
      return;
    }
    setError(null);
    onCompact(conversationId);
  };

  const clear = async () => {
    if (conversationId === null || blocked || inFlightRef.current) {
      return;
    }
    setError(null);
    inFlightRef.current = true;
    try {
      await clearConversation.mutateAsync({ conversationId });
      setConfirmingClear(false);
      await invalidateConversation(queryClient, conversationId);
      toast.success(t("chat.contextActions.cleared"));
    } catch (caught) {
      setError(describeContextError(caught, t));
      if (shouldRefetch(caught)) {
        void invalidateConversation(queryClient, conversationId);
      }
    } finally {
      inFlightRef.current = false;
    }
  };

  const rootClassName = ["context-actions", className]
    .filter(Boolean)
    .join(" ");

  return (
    <div
      className={rootClassName}
      role="group"
      aria-label={t("chat.contextActions.groupAria")}
      aria-busy={pending}
    >
      {confirmingClear ? (
        <div
          className="context-actions__confirm"
          role="group"
          aria-label={t("chat.contextActions.confirmAria")}
        >
          <span className="context-actions__question">
            {t("chat.contextActions.confirmQuestion")}
          </span>
          <button
            ref={cancelRef}
            type="button"
            className={buttonClassName({ variant: "ghost", size: "sm" })}
            onClick={cancelClear}
            data-context-cancel
          >
            {t("chat.contextActions.cancel")}
          </button>
          <button
            type="button"
            className={buttonClassName({ variant: "ink", size: "sm" })}
            onClick={() => void clear()}
            disabled={blocked}
            aria-label={t("chat.contextActions.confirmClearAria")}
          >
            {clearConversation.isPending
              ? t("chat.contextActions.clearing")
              : t("chat.contextActions.clear")}
          </button>
        </div>
      ) : (
        <>
          <button
            type="button"
            className={buttonClassName({ variant: "ghost", size: "sm" })}
            onClick={compact}
            disabled={blocked}
            title={t("chat.contextActions.compactTitle")}
            aria-label={t("chat.contextActions.compactAria")}
          >
            <Icon name="layers" size={14} />
            {compacting
              ? t("chat.contextActions.compacting")
              : t("chat.contextActions.compact")}
          </button>
          <button
            ref={clearTriggerRef}
            type="button"
            className={buttonClassName({ variant: "ghost", size: "sm" })}
            onClick={() => {
              setError(null);
              setConfirmingClear(true);
            }}
            disabled={blocked}
            title={t("chat.contextActions.clearTitle")}
            aria-label={t("chat.contextActions.clearAria")}
          >
            <Icon name="archive" size={14} />
            {t("chat.contextActions.clear")}
          </button>
        </>
      )}
      {error ? (
        <p className="context-actions__error" role="alert">
          {error}
        </p>
      ) : null}
    </div>
  );
}
