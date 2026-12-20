/**
 * Owns one live agent turn: optimistic text, tool cards, cancellation, and the
 * scoped refetch that replaces the live view with persisted entries.
 */
import { useCallback, useEffect, useRef, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";

import { ApiError } from "../../../apis/fetch-client";
import {
  cancelAgentRun,
  getAgentActiveRun,
  getListAgentSchedulesQueryKey,
} from "../../generated-apis-types/agent/agent";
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
import { followRun } from "./follow-run";
import { invalidateConversation, invalidateConversationDetail } from "../query";
import { SCHEDULE_TOOL } from "../schedule-approval";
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
  ) => Promise<boolean>;
  readonly retry: (conversationId: number, userContent?: string) => Promise<void>;
  /** Ask the agent to compact its own context now, streamed like a turn. */
  readonly compact: (conversationId: number) => Promise<void>;
  /** `grants`: the Google actions ticked on a schedule request's card. */
  readonly resolveApproval: (
    conversationId: number,
    approval: AgentApprovalSchema,
    decision: "approve" | "reject",
    grants?: readonly string[],
  ) => Promise<boolean>;
  /**
   * Follow a headless run (one the worker executes, such as a wake-up) and
   * render it like a live turn. Closing the view never stops the run.
   */
  readonly attach: (conversationId: number, runId: number) => Promise<void>;
  /** Stops the run: cancels an attached run, aborts a request-bound one. */
  readonly stop: () => void;
  /** Closes the live view only; the run keeps going when it is attached. */
  readonly detach: () => void;
  /** Id of the headless run being followed, or null. */
  readonly attachedRunId: number | null;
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
  const attachedRef = useRef<{ conversationId: number; runId: number } | null>(
    null,
  );
  const stopRequestedRef = useRef(false);
  const [attachedRunId, setAttachedRunId] = useState<number | null>(null);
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
      handleFailure?: (error: unknown) => boolean,
    ): Promise<boolean> => {
      if (activeRef.current) {
        return false;
      }

      activeRef.current = true;
      stopRequestedRef.current = false;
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
          event.type === "tool_end" &&
          event.data.name === SCHEDULE_TOOL &&
          event.data.status === "ok"
        ) {
          // The agent changed a schedule: the Schedules page reads it fresh.
          void queryClient.invalidateQueries({ queryKey: getListAgentSchedulesQueryKey() });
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
          if (handleFailure?.(error) !== true) {
            onErrorRef.current(describeError(error));
          }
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
            if (controller.signal.aborted || stopRequestedRef.current) {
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

  const attach = useCallback(
    async (conversationId: number, runId: number) => {
      if (activeRef.current) {
        return;
      }
      attachedRef.current = { conversationId, runId };
      setAttachedRunId(runId);
      try {
        await runTurn(
          conversationId,
          "",
          [],
          null,
          (signal, onEvent) =>
            followRun({
              conversationId,
              runId,
              signal,
              onEvent,
              onSnapshot: (reconnect) => {
                if (reconnect && mountedRef.current) {
                  // Finished steps now come from the stored entries.
                  setStream((current) =>
                    current
                      ? {
                          ...createStreamView(conversationId, "", [], null),
                          runId,
                        }
                      : current,
                  );
                }
                void invalidateConversationDetail(queryClient, conversationId);
              },
              onPoll: () => {
                void invalidateConversationDetail(queryClient, conversationId);
              },
            }),
          (view) => ({ ...view, runId }),
        );
      } finally {
        attachedRef.current = null;
        if (mountedRef.current) {
          setAttachedRunId(null);
        }
      }
    },
    [queryClient, runTurn],
  );

  /** Attach to the conversation's active headless run, if it has one. */
  const followActiveRun = useCallback(
    async (conversationId: number) => {
      try {
        const { run } = await getAgentActiveRun(conversationId);
        if (run && run.headless && run.status === "running") {
          await attach(conversationId, run.id);
        }
      } catch {
        // The page's own idle polling finds the run on its next tick.
      }
    },
    [attach],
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
        return false;
      }
      let busy = false;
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
        undefined,
        "message",
        (error) => {
          // A headless run is working on this conversation: follow it instead
          // of reporting an error.
          busy =
            error instanceof ApiError &&
            error.status === 409 &&
            error.code === "agent_conversation_busy";
          return busy;
        },
      );
      if (busy) {
        await followActiveRun(conversationId);
      }
      // True when the message was not sent because a headless run is busy.
      return busy;
    },
    [followActiveRun, runTurn],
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

  const detach = useCallback(() => {
    controllerRef.current?.abort();
  }, []);

  const stop = useCallback(() => {
    const attached = attachedRef.current;
    if (attached !== null) {
      // The run belongs to the worker: ask it to stop and let the attach
      // stream end with its `run_end`.
      stopRequestedRef.current = true;
      void cancelAgentRun(attached.conversationId, attached.runId).catch(
        (error: unknown) => {
          stopRequestedRef.current = false;
          onErrorRef.current(describeError(error));
        },
      );
      return;
    }
    controllerRef.current?.abort();
  }, []);

  const resolveApproval = useCallback(
    async (
      conversationId: number,
      approval: AgentApprovalSchema,
      decision: "approve" | "reject",
      grants?: readonly string[],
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
            grants,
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
    attach,
    stop,
    detach,
    attachedRunId,
    outcome,
  };
}
