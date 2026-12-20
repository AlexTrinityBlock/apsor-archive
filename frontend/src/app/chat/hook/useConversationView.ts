import { useQuery, useQueryClient } from "@tanstack/react-query";

import {
  getAgentConversationView,
  getGetAgentConversationViewQueryKey,
} from "../../generated-apis-types/agent/agent";
import { seedConversationView } from "../query";

interface ConversationViewState {
  /**
   * The opening read has settled, so the per-resource queries may run: their
   * caches are filled on success, and on failure they report the error. While
   * a stale view is read again (a conversation opened a second time), they
   * keep showing their cached data and wait, so nothing is read twice.
   */
  readonly opened: boolean;
  /** The opening read is still in flight. */
  readonly loading: boolean;
}

/**
 * Open a conversation with one `/view` request.
 *
 * The response seeds the detail, active run, approvals, and web sources
 * caches, which stay separate queries so their targeted refetches and
 * polling keep working after the open. A conversation this browser just
 * created is seeded before navigation and is never read here.
 */
export function useConversationView(
  conversationId: number | null,
  pageSize: number,
): ConversationViewState {
  const queryClient = useQueryClient();
  const id = conversationId ?? 0;
  const query = useQuery({
    queryKey: getGetAgentConversationViewQueryKey(id, { limit: pageSize }),
    queryFn: async ({ signal }) => {
      const view = await getAgentConversationView(
        id,
        { limit: pageSize },
        { signal },
      );
      seedConversationView(queryClient, view, pageSize);
      return view;
    },
    enabled: conversationId !== null,
    retry: false,
  });
  return {
    opened:
      conversationId !== null &&
      (query.isSuccess || query.isError) &&
      !query.isFetching,
    loading: conversationId !== null && query.isLoading,
  };
}
