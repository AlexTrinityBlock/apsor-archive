// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";

import {
  clipboardItemsFor,
  cutMarkersFor,
  groupPastePlan,
  itemLivesIn,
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
    const state = { ownerUserId: 3, items: [note], mode: "copy" as const };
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

describe("cut and paste", () => {
  const sibling: ClipboardItem = {
    source: "own",
    kind: "file",
    fileId: 9,
    name: "plan.md",
    path: "/docs/plan.md",
  };

  test("a moved item that collides gets a numbered name, not (copy)", () => {
    expect(pasteName("note.md", "file", new Set(["note.md"]), "cut")).toBe("note (2).md");
    expect(
      pasteName("note.md", "file", new Set(["note.md", "note (2).md"]), "cut"),
    ).toBe("note (3).md");
    expect(pasteName("trip", "folder", new Set(["trip"]), "cut")).toBe("trip (2)");
  });

  test("a cut item already in the paste folder is left where it is", () => {
    const plan = planPaste([note, folder], "/docs", ["note.md", "plan.md"], "cut");
    expect(plan[0]).toEqual({ item: note, targetPath: "/docs/note.md", alreadyHere: true });
    expect(plan[1]).toEqual({ item: folder, targetPath: "/docs/trip", alreadyHere: false });
  });

  test("a cut item moved elsewhere reserves its numbered name", () => {
    const plan = planPaste([note, sibling], "/archive", ["note.md"], "cut");
    expect(plan.map((entry) => entry.targetPath)).toEqual([
      "/archive/note (2).md",
      "/archive/plan.md",
    ]);
    expect(plan.every((entry) => !entry.alreadyHere)).toBe(true);
  });

  test("itemLivesIn compares the direct parent", () => {
    expect(itemLivesIn(note, "/docs")).toBe(true);
    expect(itemLivesIn(note, "/")).toBe(false);
    expect(itemLivesIn(folder, "/")).toBe(true);
  });

  test("groupPastePlan sorts a plan into own, shared, here, and inside-itself", () => {
    const shared: ClipboardItem = {
      source: "shared",
      kind: "file",
      shareId: 3,
      fileId: 11,
      name: "gift.md",
    };
    const plan = planPaste([note, folder, shared, sibling], "/trip/day1", [], "cut");
    const groups = groupPastePlan(
      [{ item: note, targetPath: "/docs/note.md", alreadyHere: true }, ...plan.slice(1)],
      "/trip/day1",
    );
    expect(groups.alreadyHere).toBe(1);
    expect(groups.intoItself).toEqual([folder]);
    expect(groups.shared).toEqual([{ item: shared, targetPath: "/trip/day1/gift.md" }]);
    expect(groups.own).toEqual([{ item: sibling, targetPath: "/trip/day1/plan.md" }]);
  });

  test("cut markers only exist for a cut clipboard", () => {
    const cut = { ownerUserId: 1, items: [note, folder], mode: "cut" as const };
    const markers = cutMarkersFor(cut);
    expect([...markers.fileIds]).toEqual([7]);
    expect([...markers.folderPaths]).toEqual(["/trip"]);
    expect(cutMarkersFor({ ...cut, mode: "copy" }).fileIds.size).toBe(0);
    expect(cutMarkersFor(null).folderPaths.size).toBe(0);
  });
});
