// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";

import {
  clipboardItemsFor,
  pasteName,
  pastesIntoItself,
  planPaste,
  type ClipboardItem,
} from "./library-clipboard";

const note: ClipboardItem = {
  source: "own",
  kind: "file",
  fileId: 7,
  name: "note.md",
  path: "/docs/note.md",
};
const folder: ClipboardItem = { source: "own", kind: "folder", name: "trip", path: "/trip" };

describe("pasteName", () => {
  test("keeps a free name", () => {
    expect(pasteName("note.md", "file", new Set(["other.md"]))).toBe("note.md");
  });

  test("adds (copy) before the extension, then numbers", () => {
    expect(pasteName("note.md", "file", new Set(["note.md"]))).toBe("note (copy).md");
    expect(
      pasteName("note.md", "file", new Set(["note.md", "note (copy).md"])),
    ).toBe("note (copy 2).md");
  });

  test("folders and dotfiles have no extension split", () => {
    expect(pasteName("v1.2", "folder", new Set(["v1.2"]))).toBe("v1.2 (copy)");
    expect(pasteName(".env", "file", new Set([".env"]))).toBe(".env (copy)");
  });
});

describe("planPaste", () => {
  test("reserves names across one paste", () => {
    const twin: ClipboardItem = { ...note, fileId: 8 };
    const plan = planPaste([note, twin], "/docs", ["note.md"]);
    expect(plan.map((entry) => entry.targetPath)).toEqual([
      "/docs/note (copy).md",
      "/docs/note (copy 2).md",
    ]);
  });

  test("pastes into the root", () => {
    expect(planPaste([folder], "/", [])[0]?.targetPath).toBe("/trip");
  });
});

describe("clipboard ownership", () => {
  test("only the account that copied sees the items", () => {
    const state = { ownerUserId: 3, items: [note] };
    expect(clipboardItemsFor(state, 3)).toEqual([note]);
    expect(clipboardItemsFor(state, 4)).toEqual([]);
    expect(clipboardItemsFor(state, null)).toEqual([]);
    expect(clipboardItemsFor(null, 3)).toEqual([]);
  });

  test("a folder cannot be pasted into its own subtree", () => {
    expect(pastesIntoItself(folder, "/trip")).toBe(true);
    expect(pastesIntoItself(folder, "/trip/day1")).toBe(true);
    expect(pastesIntoItself(folder, "/trip-2")).toBe(false);
    expect(pastesIntoItself(note, "/docs")).toBe(false);
  });
});
