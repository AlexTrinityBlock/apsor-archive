// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";

import { ApiError } from "../../apis/fetch-client";
import { leftActiveList } from "./live-sync";
import {
  clearsSavedConversation,
  isConversationMissing,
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

describe("archived conversations", () => {
  test("an archived conversation is not missing", () => {
    // It loads with `status: "archived"` and no error, so nothing navigates.
    expect(isConversationMissing(null)).toBe(false);
    expect(isConversationMissing(undefined)).toBe(false);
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
