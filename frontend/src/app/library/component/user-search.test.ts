// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";

import {
  accountLabel,
  isSearchableQuery,
  selectableAccounts,
  userSearchPhase,
} from "./user-search";

const base = { typed: "", debounced: "", fetching: false, failed: false, resultCount: 0 };

describe("userSearchPhase", () => {
  test("idle and too-short queries send nothing", () => {
    expect(userSearchPhase(base)).toBe("idle");
    expect(userSearchPhase({ ...base, typed: "a", debounced: "a" })).toBe("short");
    expect(isSearchableQuery(" a ")).toBe(false);
    expect(isSearchableQuery("al")).toBe(true);
  });

  test("loading while the debounce or request is pending", () => {
    expect(userSearchPhase({ ...base, typed: "ali", debounced: "al" })).toBe("loading");
    expect(userSearchPhase({ ...base, typed: "ali", debounced: "ali", fetching: true })).toBe(
      "loading",
    );
  });

  test("empty, results, and error states", () => {
    expect(userSearchPhase({ ...base, typed: "ali", debounced: "ali" })).toBe("empty");
    expect(userSearchPhase({ ...base, typed: "ali", debounced: "ali", resultCount: 2 })).toBe(
      "results",
    );
    expect(userSearchPhase({ ...base, typed: "ali", debounced: "ali", failed: true })).toBe(
      "error",
    );
  });
});

describe("account options", () => {
  test("accounts that already have access are not offered", () => {
    const accounts = [
      { user_id: 1, username: "alice", display_name: "Alice" },
      { user_id: 2, username: "bob", display_name: null },
    ];
    expect(selectableAccounts(accounts, new Set([1])).map((a) => a.user_id)).toEqual([2]);
  });

  test("labels show the display name with the username", () => {
    expect(accountLabel({ username: "alice", display_name: "Alice A" })).toBe(
      "Alice A (@alice)",
    );
    expect(accountLabel({ username: "bob", display_name: null })).toBe("@bob");
    expect(accountLabel({ username: "bob", display_name: "bob" })).toBe("@bob");
  });
});
