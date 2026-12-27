import type { AgentConversationSchema } from "../../generated-apis-types/schemas";

/**
 * Conversations the rail may render.
 *
 * Archived rows are hidden defensively: the UI has no conversation delete,
 * and an archived conversation never opens, so a stale or unfiltered list
 * must never bring one back. `removedIds` covers the window between an
 * optimistic archive and the refetch that drops the row.
 */
export function visibleConversations(
  conversations: readonly AgentConversationSchema[],
  removedIds: ReadonlySet<number>,
): AgentConversationSchema[] {
  return conversations.filter(
    (conversation) =>
      conversation.status !== "archived" && !removedIds.has(conversation.id),
  );
}

/** The time the rail orders by: the last entry, else the creation time. */
export function conversationTime(conversation: AgentConversationSchema): number {
  const raw = conversation.last_entry_at ?? conversation.created_at;
  const time = Date.parse(raw);
  return Number.isNaN(time) ? 0 : time;
}

/** The visible conversations in the rail's order, most recent first. */
export function orderedConversations(
  conversations: readonly AgentConversationSchema[],
  removedIds: ReadonlySet<number>,
): AgentConversationSchema[] {
  return visibleConversations(conversations, removedIds).sort(
    (left, right) => conversationTime(right) - conversationTime(left),
  );
}

/**
 * The rail's first conversation (the most recent active one), skipping
 * `excludedIds`, or null when there is none.
 */
export function latestConversation(
  conversations: readonly AgentConversationSchema[],
  excludedIds: ReadonlySet<number>,
): AgentConversationSchema | null {
  return orderedConversations(conversations, excludedIds)[0] ?? null;
}
