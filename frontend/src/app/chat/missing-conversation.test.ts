// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";

import { ApiError } from "../../apis/fetch-client";
import type {
  AgentConversationSchema,
  AgentConversationSchemaStatus,
} from "../generated-apis-types/schemas";
import { leftActiveList } from "./live-sync";
import {
  ARCHIVED_CONVERSATION_TOAST,
  archivedNavigation,
  clearsSavedConversation,
  isConversationArchived,
  isConversationMissing,
  mergeCarriedDraft,
  isResumedRoute,
  missingConversationToast,
  newConversationState,
  notFoundNavigation,
  readCarriedDraft,
} from "./missing-conversation";

const notFound = new ApiError(
  404,
  "agent_conversation_not_found",
  "Agent conversation 397 was not found.",
  null,
);
const forbidden = new ApiError(403, "forbidden", "Forbidden", null);
const serverError = new ApiError(500, "internal_error", "Boom", null);
const networkError = new TypeError("Failed to fetch");

describe("notFoundNavigation", () => {
  test("a resumed conversation that is gone starts a new one with the resume toast", () => {
    const context = { resumed: true, seen: false };
    expect(notFoundNavigation(notFound, context)).toBe("new");
    expect(missingConversationToast(context)).toBe("chat.page.resumeMissingToast");
    expect(clearsSavedConversation("new")).toBe(true);
  });

  test("an explicit open of a missing conversation shows the not-found screen", () => {
    expect(notFoundNavigation(notFound, { resumed: false, seen: false })).toBe(
      "not-found-screen",
    );
    expect(clearsSavedConversation("not-found-screen")).toBe(true);
  });

  test("another account's id (403 or 404) is treated as not found", () => {
    expect(isConversationMissing(forbidden)).toBe(true);
    expect(notFoundNavigation(forbidden, { resumed: false, seen: false })).toBe(
      "not-found-screen",
    );
    expect(notFoundNavigation(forbidden, { resumed: true, seen: false })).toBe("new");
  });

  test("network errors and 5xx keep the error state, resumed or not", () => {
    for (const error of [serverError, networkError]) {
      expect(isConversationMissing(error)).toBe(false);
      expect(notFoundNavigation(error, { resumed: true, seen: false })).toBe("error");
      expect(notFoundNavigation(error, { resumed: false, seen: true })).toBe("error");
    }
    expect(clearsSavedConversation("error")).toBe(false);
    expect(clearsSavedConversation(null)).toBe(false);
  });

  test("a conversation deleted while open starts a new one with the elsewhere toast", () => {
    for (const resumed of [false, true]) {
      const context = { resumed, seen: true };
      expect(notFoundNavigation(notFound, context)).toBe("new");
      expect(missingConversationToast(context)).toBe(
        "chat.page.deletedElsewhereToast",
      );
    }
  });
});

/** A list row; the archived rule reads `id`, `status`, and the times. */
function row(
  id: number,
  lastEntryAt: string | null,
  status: AgentConversationSchemaStatus = "active",
): AgentConversationSchema {
  return {
    archived_at: status === "archived" ? "2026-12-20T00:00:00Z" : null,
    created_at: "2026-12-01T00:00:00Z",
    deleted_at: null,
    fork_at_entry_id: null,
    id,
    last_entry_at: lastEntryAt,
    model: "mock",
    parent_conversation_id: null,
    provider: "mock",
    provider_session_id: `session-${id}`,
    status,
    title: `Conversation ${id}`,
    unread: false,
    updated_at: "2026-12-01T00:00:00Z",
  };
}

describe("archived conversations", () => {
  test("an archived conversation is not missing", () => {
    // It loads with `status: "archived"` and no error: the archived rule
    // moves the page, never the not-found rule.
    expect(isConversationMissing(null)).toBe(false);
    expect(isConversationMissing(undefined)).toBe(false);
    expect(isConversationArchived({ status: "archived" })).toBe(true);
    expect(isConversationArchived({ status: "active" })).toBe(false);
    expect(isConversationArchived(null)).toBe(false);
  });

  test("moves to the rail's first conversation, the most recent one", () => {
    const rows = [
      row(3, "2026-12-25T08:00:00Z"),
      row(8, "2026-12-27T09:00:00Z"),
      row(5, null),
    ];
    expect(
      archivedNavigation({ archivedIds: new Set([4]), rows, listLoading: false }),
    ).toEqual({ kind: "open", conversationId: 8 });
  });

  test("never targets the archived conversation or another archived row", () => {
    // A stale list can still show the open conversation as active, and an
    // unfiltered one can carry archived rows.
    const rows = [
      row(4, "2026-12-27T10:00:00Z"),
      row(9, "2026-12-27T09:00:00Z", "archived"),
      row(6, "2026-12-27T08:00:00Z"),
      row(2, "2026-12-26T08:00:00Z"),
    ];
    expect(
      archivedNavigation({ archivedIds: new Set([4]), rows, listLoading: false }),
    ).toEqual({ kind: "open", conversationId: 6 });
    // Every conversation this page already found archived is skipped too,
    // so two stale rows cannot bounce the page back and forth.
    expect(
      archivedNavigation({
        archivedIds: new Set([4, 6]),
        rows,
        listLoading: false,
      }),
    ).toEqual({ kind: "open", conversationId: 2 });
  });

  test("starts a new conversation when no active one is left", () => {
    expect(
      archivedNavigation({
        archivedIds: new Set([4]),
        rows: [row(4, "2026-12-27T10:00:00Z"), row(7, null, "archived")],
        listLoading: false,
      }),
    ).toEqual({ kind: "new" });
    expect(
      archivedNavigation({ archivedIds: new Set([4]), rows: [], listLoading: false }),
    ).toEqual({ kind: "new" });
    // A list that failed to load leaves no target either.
    expect(
      archivedNavigation({
        archivedIds: new Set([4]),
        rows: undefined,
        listLoading: false,
      }),
    ).toEqual({ kind: "new" });
  });

  test("waits for the conversation list instead of showing the archived thread", () => {
    expect(
      archivedNavigation({
        archivedIds: new Set([4]),
        rows: undefined,
        listLoading: true,
      }),
    ).toEqual({ kind: "wait" });
  });

  test("one toast says where the reader is", () => {
    expect(ARCHIVED_CONVERSATION_TOAST).toBe("chat.page.archivedMovedToast");
  });

  test("unsent text moves into the target without losing either draft", () => {
    expect(mergeCarriedDraft("", "half a thought")).toBe("half a thought");
    expect(mergeCarriedDraft("already here", "")).toBe("already here");
    expect(mergeCarriedDraft("already here", "   ")).toBe("already here");
    expect(mergeCarriedDraft("already here", "half a thought")).toBe(
      "already here\n\nhalf a thought",
    );
  });

  test("leaving the active list only re-reads the detail once it was listed", () => {
    const rows = [{ id: 4 }, { id: 9 }];
    expect(leftActiveList(9, rows, [{ id: 4 }])).toBe(true);
    expect(leftActiveList(9, rows, rows)).toBe(false);
    expect(leftActiveList(9, undefined, [{ id: 4 }])).toBe(false);
    expect(leftActiveList(9, [{ id: 4 }], [{ id: 4 }])).toBe(false);
    expect(leftActiveList(9, rows, undefined)).toBe(false);
  });
});

describe("route state", () => {
  test("only an exact resumed flag marks a resume", () => {
    expect(isResumedRoute({ resumed: true })).toBe(true);
    expect(isResumedRoute({ resumed: "true" })).toBe(false);
    expect(isResumedRoute(null)).toBe(false);
    expect(isResumedRoute({ draft: "hello" })).toBe(false);
  });

  test("unsent text is carried as a composer draft, never a sendable draft", () => {
    const state = newConversationState("half a thought");
    expect(state).toEqual({ composerDraft: "half a thought" });
    expect(readCarriedDraft(state)).toBe("half a thought");
    expect((state as { draft?: unknown }).draft).toBeUndefined();
    expect(newConversationState("   ")).toBeNull();
    expect(readCarriedDraft(null)).toBe("");
    expect(readCarriedDraft({ composerDraft: 3 })).toBe("");
  });
});
