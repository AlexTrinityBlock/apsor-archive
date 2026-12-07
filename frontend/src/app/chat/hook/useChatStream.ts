/**
 * Owns one live agent turn: optimistic text, tool cards, cancellation, and the
 * scoped refetch that replaces the live view with persisted entries.
 */
import { useCallback, useEffect, useRef, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";

import { ApiError } from "../../../apis/fetch-client";
import {
  streamAgentApproval,
  streamAgentCompaction,
  streamAgentMessage,
  streamAgentRetry,
  type AgentPageContextPayload,
  type AgentStreamEvent,
} from "../../../apis/agent-stream";
import {
  getActiveLocale,
  translate,
  translateApiErrorWithActiveLocale,
} from "../../i18n";
import type { AgentApprovalSchema } from "../../generated-apis-types/schemas";
import { invalidateConversation } from "../query";
import type { ChatFileView } from "../types";
import {
  applyStreamEvents,
  createStreamView,
  isDeltaEvent,
  seedResolvedApproval,
  settleInterruptedStream,
  type ChatStreamPurpose,
  type ChatStreamView,
} from "./stream-reducer";

export type {
  ChatStreamPurpose,
  ChatStreamSegment,
  ChatStreamTool,
  ChatStreamView,
} from "./stream-reducer";

interface UseChatStreamResult {
  readonly stream: ChatStreamView | null;
  readonly isStreaming: boolean;
  readonly start: (
    conversationId: number,
    content: string,
    pageContext?: AgentPageContextPayload,
    attachments?: readonly ChatFileView[],
  ) => Promise<void>;
  readonly retry: (conversationId: number, userContent?: string) => Promise<void>;
  /** Ask the agent to compact its own context now, streamed like a turn. */
  readonly compact: (conversationId: number) => Promise<void>;
  readonly resolveApproval: (
    conversationId: number,
    approval: AgentApprovalSchema,
    decision: "approve" | "reject",
  ) => Promise<boolean>;
  readonly stop: () => void;
  /** How the most recent turn ended; null while a turn runs or before any. */
  readonly outcome: StreamOutcome | null;
}

/** The settled result of the last turn, announced to screen readers. */
export type StreamOutcome = "complete" | "stopped" | "failed";

function describeError(error: unknown): string {
  if (error instanceof ApiError) {
    return translateApiErrorWithActiveLocale(
      error,
      "chat.errors.agentUnanswered",
    );
  }
  if (error instanceof Error && error.message.length > 0) {
    return error.message;
  }
  return translate(getActiveLocale(), "chat.errors.agentUnanswered");
}

/** Starts, feeds, and cancels the single active turn for the chat page. */
export function useChatStream(
  onError: (message: string) => void,
): UseChatStreamResult {
  const queryClient = useQueryClient();
  const [stream, setStream] = useState<ChatStreamView | null>(null);
  const [outcome, setOutcome] = useState<StreamOutcome | null>(null);
  const controllerRef = useRef<AbortController | null>(null);
  const activeRef = useRef(false);
  const mountedRef = useRef(true);
  const onErrorRef = useRef(onError);

  useEffect(() => {
    onErrorRef.current = onError;
  }, [onError]);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      controllerRef.current?.abort();
    };
  }, []);

  const runTurn = useCallback(
    async (
      conversationId: number,
      userContent: string,
      userAttachments: readonly ChatFileView[],
      pageContextKey: string | null,
      execute: (
        signal: AbortSignal,
        onEvent: (event: AgentStreamEvent) => void,
      ) => Promise<void>,
      seed?: (view: ChatStreamView) => ChatStreamView,
      purpose: ChatStreamPurpose = "message",
    ): Promise<boolean> => {
      if (activeRef.current) {
        return false;
      }

      activeRef.current = true;
      setOutcome(null);
      let ok = true;
      const controller = new AbortController();
      controllerRef.current = controller;
      const initial = createStreamView(
        conversationId,
        userContent,
        userAttachments,
        pageContextKey,
        purpose,
      );
      setStream(seed ? seed(initial) : initial);

      // Token deltas are buffered to one state update per animation frame;
      // any structural event flushes the buffer first so order never changes.
      let pending: AgentStreamEvent[] = [];
      let frame: number | null = null;
      const flush = () => {
        if (frame !== null) {
          cancelAnimationFrame(frame);
          frame = null;
        }
        if (pending.length === 0 || !mountedRef.current) {
          pending = [];
          return;
        }
        const batch = pending;
        pending = [];
        setStream((current) =>
          current ? applyStreamEvents(current, batch) : current,
        );
      };

      let terminal = false;
      const handleEvent = (event: AgentStreamEvent) => {
        if (event.type === "error") {
          ok = false;
          onErrorRef.current(event.data.detail);
        }
        if (
          event.type === "run_end" ||
          event.type === "error" ||
          // Code wrote the boundary without a model turn: no run events come.
          (event.type === "compaction_end" &&
            event.data.compaction_run_id === null)
        ) {
          terminal = true;
        }
        if (!mountedRef.current) {
          return;
        }
        pending.push(event);
        if (!isDeltaEvent(event)) {
          flush();
        } else if (frame === null) {
          frame = requestAnimationFrame(() => {
            frame = null;
            flush();
          });
        }
      };

      try {
        await execute(controller.signal, handleEvent);
        if (!terminal && !controller.signal.aborted) {
          ok = false;
          onErrorRef.current(
            translate(getActiveLocale(), "chat.errors.streamClosed"),
          );
        }
      } catch (error) {
        if (!controller.signal.aborted) {
          ok = false;
          onErrorRef.current(describeError(error));
        }
      } finally {
        flush();
        if (!terminal && mountedRef.current) {
          const settled = controller.signal.aborted ? "done" : "failed";
          setStream((current) =>
            current ? settleInterruptedStream(current, settled) : current,
          );
        }
        try {
          await invalidateConversation(queryClient, conversationId);
        } catch {
          // The stream still settles; the next read can refetch the thread.
        } finally {
          activeRef.current = false;
          if (mountedRef.current) {
            let settled: StreamOutcome = "complete";
            if (controller.signal.aborted) {
              settled = "stopped";
            } else if (!ok) {
              settled = "failed";
            }
            setOutcome(settled);
          }
          controllerRef.current = null;
          if (mountedRef.current) {
            setStream(null);
          }
        }
      }
      return ok;
    },
    [queryClient],
  );

  const start = useCallback(
    async (
      conversationId: number,
      content: string,
      pageContext?: AgentPageContextPayload,
      attachments: readonly ChatFileView[] = [],
    ) => {
      const trimmed = content.trim();
      if (trimmed.length === 0 && attachments.length === 0) {
        return;
      }
      await runTurn(
        conversationId,
        trimmed,
        attachments,
        pageContext?.key ?? null,
        (signal, onEvent) =>
          streamAgentMessage({
            conversationId,
            content: trimmed,
            fileIds: attachments.flatMap((file) =>
              file.fileId === null ? [] : [file.fileId],
            ),
            pageContext,
            signal,
            onEvent,
          }),
      );
    },
    [runTurn],
  );

  const retry = useCallback(
    async (conversationId: number, userContent?: string) => {
      const content = userContent?.trim() ?? "";
      await runTurn(
        conversationId,
        content,
        [],
        null,
        (signal, onEvent) =>
          streamAgentRetry({
            conversationId,
            signal,
            onEvent,
          }),
      );
    },
    [runTurn],
  );

  const compact = useCallback(
    async (conversationId: number) => {
      await runTurn(
        conversationId,
        "",
        [],
        null,
        (signal, onEvent) =>
          streamAgentCompaction({ conversationId, signal, onEvent }),
        undefined,
        "compaction",
      );
    },
    [runTurn],
  );

  const stop = useCallback(() => {
    controllerRef.current?.abort();
  }, []);

  const resolveApproval = useCallback(
    async (
      conversationId: number,
      approval: AgentApprovalSchema,
      decision: "approve" | "reject",
    ) => {
      // The resolution request runs the approved write before it streams, so
      // the live turn shows the write as a pending step right away instead of
      // leaving the reader on a spinner until the server answers.
      return runTurn(
        conversationId,
        "",
        [],
        null,
        (signal, onEvent) =>
          streamAgentApproval({
            approvalId: approval.id,
            decision,
            signal,
            onEvent,
          }),
        (view) =>
          seedResolvedApproval(view, {
            runId: approval.run_id,
            callId: approval.tool_call_id,
            name: approval.tool_name,
            arguments: approval.arguments,
            decision,
          }),
      );
    },
    [runTurn],
  );

  return {
    stream,
    isStreaming: stream !== null,
    start,
    retry,
    compact,
    resolveApproval,
    stop,
    outcome,
  };
}
