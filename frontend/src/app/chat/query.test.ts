// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";
import { QueryClient } from "@tanstack/react-query";

import {
  getGetAgentActiveRunQueryKey,
  getGetAgentConversationQueryKey,
  getGetAgentConversationViewQueryKey,
  getListAgentApprovalsQueryKey,
  getListAgentWebSourcesQueryKey,
} from "../generated-apis-types/agent/agent";
import type {
  AgentConversationSchema,
  AgentConversationViewSchema,
} from "../generated-apis-types/schemas";
import {
  emptyConversationView,
  seedConversationView,
  seedNewConversation,
} from "./query";

const CREATED: AgentConversationSchema = {
  id: 41,
  title: "Plans",
  status: "active",
  provider: "deepseek",
  model: "deepseek-flash",
  provider_session_id: "00000000-0000-0000-0000-000000000041",
  parent_conversation_id: null,
  fork_at_entry_id: null,
  archived_at: null,
  deleted_at: null,
  last_entry_at: null,
  created_at: "2026-12-20T00:00:00Z",
  updated_at: "2026-12-20T00:00:00Z",
  unread: false,
};

function cached(client: QueryClient, key: readonly unknown[]): unknown {
  return client.getQueryData(key);
}

describe("seedConversationView", () => {
  test("fills every per-resource cache the chat page reads", () => {
    const client = new QueryClient();
    const view: AgentConversationViewSchema = {
      ...emptyConversationView(CREATED),
      web_sources: [{ ref: "w1", url: "https://example.com", title: null }],
    };
    seedConversationView(client, view, 200);

    expect(
      cached(client, getGetAgentConversationQueryKey(41, { limit: 200 })),
    ).toEqual(view.conversation);
    expect(cached(client, getGetAgentActiveRunQueryKey(41))).toEqual({
      run: null,
    });
    expect(
      cached(client, getListAgentApprovalsQueryKey(41, { status: "pending" })),
    ).toEqual(view.pending_approvals);
    expect(
      cached(client, getListAgentApprovalsQueryKey(41, { status: "expired" })),
    ).toEqual(view.expired_approvals);
    expect(cached(client, getListAgentWebSourcesQueryKey(41))).toEqual(
      view.web_sources,
    );
    // The detail is keyed by the page size the page asks for.
    expect(
      cached(client, getGetAgentConversationQueryKey(41, { limit: 50 })),
    ).toBeUndefined();
  });
});

describe("seedNewConversation", () => {
  test("opens a just-created conversation as empty, with no request", () => {
    const client = new QueryClient();
    seedNewConversation(client, CREATED, 200);

    const view = cached(
      client,
      getGetAgentConversationViewQueryKey(41, { limit: 200 }),
    ) as AgentConversationViewSchema;
    expect(view.conversation.id).toBe(41);
    expect(view.conversation.title).toBe("Plans");
    expect(view.conversation.entries).toEqual([]);
    expect(view.conversation.active_run).toBeNull();
    expect(view.pending_approvals.resources).toEqual([]);
    expect(view.expired_approvals.total_results).toBe(0);
    expect(
      cached(client, getGetAgentConversationQueryKey(41, { limit: 200 })),
    ).toEqual(view.conversation);
    expect(cached(client, getListAgentWebSourcesQueryKey(41))).toEqual([]);
  });
});
