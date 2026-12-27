import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef } from "react";

import { useGetAgentActiveRun } from "../../generated-apis-types/agent/agent";
import type {
  AgentConversationSchema,
  AgentRunSchema,
} from "../../generated-apis-types/schemas";
import {
  ACTIVE_RUN_POLL_MS,
  activeRunChanged,
  activeRunPollEnabled,
  leftActiveList,
  staleDetailStamp,
} from "../live-sync";
import { isConversationMissing } from "../missing-conversation";
import { invalidateConversationDetail } from "../query";

interface LiveSyncInput {
  readonly conversationId: number | null;
  /** False until the page's opening read has filled the caches. */
  readonly opened: boolean;
  /** A turn is streaming or a run is already attached. */
  readonly streaming: boolean;
  readonly conversation:
    | (Pick<AgentConversationSchema, "id" | "status" | "last_entry_at" | "background_activity_at"> & {
        readonly active_run?: AgentRunSchema | null;
      })
    | null;
  /** When the loaded detail was last fetched (React Query `dataUpdatedAt`). */
  readonly conversationUpdatedAt: number;
  /** The polled conversation list rows. */
  readonly listRows: readonly AgentConversationSchema[] | undefined;
}

/**
 * Keeps the open conversation in step with runs the browser did not start.
 *
 * While the page is idle and visible it polls the conversation's active run
 * (React Query pauses `refetchInterval` while the tab is hidden), refetches
 * the detail when that run appears, ends, or is replaced, and refetches it
 * when the polled list row shows newer entries than the loaded detail.
 * Returns the freshest known active run, which the page attaches to.
 */
export function useConversationLiveSync({
  conversationId,
  opened,
  streaming,
  conversation,
  conversationUpdatedAt,
  listRows,
}: LiveSyncInput): AgentRunSchema | null {
  const queryClient = useQueryClient();
  const activeRunQuery = useGetAgentActiveRun(conversationId ?? 0, {
    query: {
      enabled:
        opened &&
        activeRunPollEnabled({
          conversationId,
          streaming,
          archived: conversation?.status === "archived",
        }),
      refetchInterval: ACTIVE_RUN_POLL_MS,
      retry: false,
    },
  });

  // A run that appears, ends, or is replaced changes the stored thread (its
  // divider entry first): refetch the detail, even for a run that finished
  // between two polls and was never attached.
  const polledRunId = activeRunQuery.data
    ? (activeRunQuery.data.run?.id ?? null)
    : undefined;
  const lastPolledRun = useRef<{
    readonly conversationId: number | null;
    readonly runId: number | null | undefined;
  }>({ conversationId: null, runId: undefined });
  useEffect(() => {
    const previous =
      lastPolledRun.current.conversationId === conversationId
        ? lastPolledRun.current.runId
        : undefined;
    lastPolledRun.current = { conversationId, runId: polledRunId };
    if (conversationId === null || streaming || !activeRunChanged(previous, polledRunId)) {
      return;
    }
    void invalidateConversationDetail(queryClient, conversationId);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- only a poll result triggers this
  }, [conversationId, polledRunId]);

  // The polled list row moving past the loaded detail (new entries or
  // background activity) refetches the detail once per new stamp.
  const openRow = listRows?.find((item) => item.id === conversationId) ?? null;
  const detailStamp = streaming ? null : staleDetailStamp(openRow, conversation);
  const lastDetailStamp = useRef<string | null>(null);
  useEffect(() => {
    if (
      conversationId === null ||
      detailStamp === null ||
      detailStamp === lastDetailStamp.current
    ) {
      return;
    }
    lastDetailStamp.current = detailStamp;
    void invalidateConversationDetail(queryClient, conversationId);
  }, [conversationId, detailStamp, queryClient]);

  // A conversation deleted on another device answers the active-run poll
  // with "not found", and one archived elsewhere leaves the polled active
  // list. Either way the detail is read again: the page then starts a new
  // conversation (deleted) or moves to the latest active one (archived).
  const pollMissing = isConversationMissing(activeRunQuery.error);
  useEffect(() => {
    if (conversationId !== null && pollMissing) {
      void invalidateConversationDetail(queryClient, conversationId);
    }
  }, [conversationId, pollMissing, queryClient]);
  const previousList = useRef<{
    readonly conversationId: number | null;
    readonly rows: readonly AgentConversationSchema[] | undefined;
  }>({ conversationId: null, rows: undefined });
  useEffect(() => {
    const previous =
      previousList.current.conversationId === conversationId
        ? previousList.current.rows
        : undefined;
    previousList.current = { conversationId, rows: listRows };
    if (conversationId !== null && leftActiveList(conversationId, previous, listRows)) {
      void invalidateConversationDetail(queryClient, conversationId);
    }
  }, [conversationId, listRows, queryClient]);

  // Whichever read is newer wins: a poll can see a run the loaded detail
  // predates, and a refetched detail can see one before the next poll.
  return activeRunQuery.data &&
    activeRunQuery.dataUpdatedAt >= conversationUpdatedAt
    ? (activeRunQuery.data.run ?? null)
    : (conversation?.active_run ?? null);
}
