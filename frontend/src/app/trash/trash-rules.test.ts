// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";

import {
  isArchiveViewQueryKey,
  isTrashQueryKey,
  middleTruncatePath,
  normalizeTrashPath,
  parentPath,
  readTrashUrl,
  restoreMessage,
  trashCrumbs,
  trashEntryUrl,
  trashUrl,
} from "./trash-rules";

describe("trash URL state", () => {
  test("defaults to the location view at the root", () => {
    expect(readTrashUrl(new URLSearchParams(""))).toEqual({
      view: "location",
      location: "/",
      query: "",
      focus: null,
    });
    expect(readTrashUrl(new URLSearchParams(""), "recent").view).toBe("recent");
  });

  test("reads view, location, query, and focus", () => {
    const state = readTrashUrl(
      new URLSearchParams("view=location&loc=/Photos//2019/&q=%20inv%20&focus=7"),
    );
    expect(state).toEqual({ view: "location", location: "/Photos/2019", query: "inv", focus: 7 });
    expect(readTrashUrl(new URLSearchParams("view=bogus&focus=-1")).focus).toBeNull();
  });

  test("builds short links and lets a search replace the view", () => {
    expect(trashUrl()).toBe("/trash");
    expect(trashUrl({ view: "recent" })).toBe("/trash?view=recent");
    expect(trashUrl({ view: "location", location: "/A B" })).toBe(
      "/trash?view=location&loc=%2FA+B",
    );
    expect(trashUrl({ query: "x", view: "recent", location: "/a" })).toBe("/trash?q=x");
    expect(trashUrl({ focus: 4 })).toBe("/trash?focus=4");
    expect(trashEntryUrl(3)).toBe("/trash/e/3");
    expect(trashEntryUrl(3, "/raw/")).toBe("/trash/e/3?path=%2Fraw");
  });
});

describe("trash paths", () => {
  test("normalizes and splits original locations", () => {
    expect(normalizeTrashPath("../a/./b/")).toBe("/a/b");
    expect(normalizeTrashPath(null)).toBe("/");
    expect(parentPath("/a/b.txt")).toBe("/a");
    expect(parentPath("/b.txt")).toBe("/");
    expect(trashCrumbs("/Photos/2019")).toEqual([
      { name: "Photos", path: "/Photos" },
      { name: "2019", path: "/Photos/2019" },
    ]);
    expect(trashCrumbs("/")).toEqual([]);
  });

  test("elides the middle of a long location", () => {
    expect(middleTruncatePath("/short")).toBe("/short");
    expect(middleTruncatePath("/Photos/2019/Summer/Beach day", 24)).toBe("/Photos/…/Beach day");
  });

  test("recognizes basket query keys", () => {
    expect(isTrashQueryKey(["/api/v1/trash", { view: "recent" }])).toBe(true);
    expect(isTrashQueryKey(["/api/v1/trash/totals"])).toBe(true);
    expect(isTrashQueryKey(["/api/v1/paths"])).toBe(false);
    expect(isArchiveViewQueryKey(["/api/v1/files/12"])).toBe(true);
    expect(isArchiveViewQueryKey(["/api/v1/files/12/chunks/0"])).toBe(true);
    expect(isArchiveViewQueryKey(["/api/v1/paths", { path: "/" }])).toBe(true);
    expect(isArchiveViewQueryKey(["/api/v1/trash"])).toBe(false);
  });
});

describe("restore wording", () => {
  test("names the folder, or the new name when the place was taken", () => {
    const back = restoreMessage(
      {
        name: "a.txt",
        original_path: "/Notes/a.txt",
        restored_path: "/Notes/a.txt",
        renamed: false,
        folders_recreated: true,
      },
      "File library",
    );
    expect(back).toEqual({
      key: "trash.toast.restored",
      values: { folder: "/Notes", name: "a.txt" },
      foldersRecreated: true,
      renamed: false,
    });
    const renamed = restoreMessage(
      {
        name: "a.txt",
        original_path: "/a.txt",
        restored_path: "/a (restored).txt",
        renamed: true,
        folders_recreated: false,
      },
      "File library",
    );
    expect(renamed.key).toBe("trash.toast.restoredRenamed");
    expect(renamed.values).toEqual({
      folder: "File library",
      name: "a.txt",
      newName: "a (restored).txt",
    });
  });

  test("a folder merges into its place and counts renamed files", () => {
    const merged = restoreMessage(
      {
        kind: "folder",
        name: "Album",
        original_path: "/Album",
        restored_path: "/Album",
        renamed: true,
        renamed_files: 2,
        folders_recreated: false,
      },
      "File library",
    );
    expect(merged.key).toBe("trash.toast.restoredMerged");
    expect(merged.values).toEqual({ folder: "File library", name: "Album", count: "2" });
    expect(merged.renamed).toBe(true);
    const clean = restoreMessage(
      {
        kind: "folder",
        name: "Album",
        original_path: "/Album",
        restored_path: "/Album",
        renamed: false,
        renamed_files: 0,
        folders_recreated: false,
      },
      "File library",
    );
    expect(clean.key).toBe("trash.toast.restored");
  });
});
