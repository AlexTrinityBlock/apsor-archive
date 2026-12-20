/**
 * Scoped React Query invalidations for one conversation.
 *
 * A conversation list key is the API path alone, so invalidating that prefix
 * refreshes every `status`/`limit` variant. Detail and entry keys are nested
 * below the conversation id and are invalidated separately.
 */
import type { QueryClient } from "@tanstack/react-query";

import {
  getGetAgentActiveRunQueryKey,
  getGetAgentConversationQueryKey,
  getGetAgentConversationViewQueryKey,
  getListAgentApprovalsQueryKey,
  getListAgentConversationsQueryKey,
  getListAgentEntriesQueryKey,
  getListAgentWebSourcesQueryKey,
} from "../generated-apis-types/agent/agent";
import type {
  AgentConversationSchema,
  AgentConversationViewSchema,
  ListResponseSchemaAgentApprovalSchema,
} from "../generated-apis-types/schemas";

const CONVERSATION_LIST_KEY = getListAgentConversationsQueryKey();

export function invalidateConversationList(client: QueryClient): Promise<void> {
  return client.invalidateQueries({ queryKey: CONVERSATION_LIST_KEY });
}

export function invalidateConversationDetail(
  client: QueryClient,
  conversationId: number,
): Promise<void> {
  return Promise.all([
    client.invalidateQueries({
      queryKey: getGetAgentConversationQueryKey(conversationId),
    }),
    client.invalidateQueries({
      queryKey: getListAgentEntriesQueryKey(conversationId),
    }),
    client.invalidateQueries({
      queryKey: getListAgentApprovalsQueryKey(conversationId),
    }),
    client.invalidateQueries({
      queryKey: getListAgentWebSourcesQueryKey(conversationId),
    }),
  ]).then(() => undefined);
}

export function invalidateConversation(
  client: QueryClient,
  conversationId: number,
): Promise<void> {
  return Promise.all([
    invalidateConversationList(client),
    invalidateConversationDetail(client, conversationId),
  ]).then(() => undefined);
}

const NO_APPROVALS: ListResponseSchemaAgentApprovalSchema = {
  items_per_page: 0,
  resources: [],
  start_index: 0,
  total_results: 0,
};

/**
 * The opening view of a conversation this browser just created: no entries
 * on the page yet, no run, approvals, or web sources.
 */
export function emptyConversationView(
  created: AgentConversationSchema,
): AgentConversationViewSchema {
  return {
    conversation: {
      ...created,
      active_run: null,
      compaction_run_statuses: {},
      entries: [],
      entries_has_more: false,
      entries_has_previous: false,
      entries_next_after_id: null,
      entries_previous_before_id: null,
      entries_total: 0,
      last_page_context_key: null,
    },
    active_run: { run: null },
    pending_approvals: NO_APPROVALS,
    expired_approvals: NO_APPROVALS,
    web_sources: [],
  };
}

/**
 * Fill the per-resource caches the chat page reads from one opening view.
 *
 * The page opens a conversation with a single `/view` request; the detail,
 * active run, approvals, and web sources stay separate queries so their
 * targeted refetches and polling keep working after the open.
 */
export function seedConversationView(
  client: QueryClient,
  view: AgentConversationViewSchema,
  pageSize: number,
): void {
  const id = view.conversation.id;
  client.setQueryData(
    getGetAgentConversationQueryKey(id, { limit: pageSize }),
    view.conversation,
  );
  client.setQueryData(getGetAgentActiveRunQueryKey(id), view.active_run);
  client.setQueryData(
    getListAgentApprovalsQueryKey(id, { status: "pending" }),
    view.pending_approvals,
  );
  client.setQueryData(
    getListAgentApprovalsQueryKey(id, { status: "expired" }),
    view.expired_approvals,
  );
  client.setQueryData(getListAgentWebSourcesQueryKey(id), view.web_sources);
}

/**
 * Open a conversation this browser just created without asking the server:
 * the view and every per-resource cache start from the known empty state.
 */
export function seedNewConversation(
  client: QueryClient,
  created: AgentConversationSchema,
  pageSize: number,
): void {
  const view = emptyConversationView(created);
  client.setQueryData(
    getGetAgentConversationViewQueryKey(created.id, { limit: pageSize }),
    view,
  );
  seedConversationView(client, view, pageSize);
}
