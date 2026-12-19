// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";

import {
  isArchiveViewQueryKey,
  isTrashQueryKey,
  formatStoredSort,
  nextSort,
  normalizeTrashPath,
  parseStoredSort,
  parentPath,
  readTrashUrl,
  restoreMessage,
  trashCrumbs,
  trashEntryUrl,
  trashUrl,
} from "./trash-rules";

describe("trash URL state", () => {
  test("defaults to the newest deletion first", () => {
    expect(readTrashUrl(new URLSearchParams(""))).toEqual({
      sort: "deleted_at",
      order: "desc",
      query: "",
      focus: null,
    });
  });

  test("reads sort, order, query, and focus; the URL beats the remembered sort", () => {
    const remembered = { sort: "size", order: "asc" } as const;
    expect(readTrashUrl(new URLSearchParams("q=x"), remembered).sort).toBe("size");
    const state = readTrashUrl(
      new URLSearchParams("sort=name&order=desc&q=%20inv%20&focus=7"),
      remembered,
    );
    expect(state).toEqual({ sort: "name", order: "desc", query: "inv", focus: 7 });
    expect(readTrashUrl(new URLSearchParams("sort=name")).order).toBe("asc");
    expect(readTrashUrl(new URLSearchParams("sort=bogus&focus=-1")).focus).toBeNull();
    expect(readTrashUrl(new URLSearchParams("sort=bogus")).sort).toBe("deleted_at");
  });

  test("builds short links", () => {
    expect(trashUrl()).toBe("/trash");
    expect(trashUrl({ sort: "name", order: "desc" })).toBe("/trash?sort=name&order=desc");
    expect(trashUrl({ sort: "size" })).toBe("/trash?sort=size&order=desc");
    expect(trashUrl({ query: "x" })).toBe("/trash?q=x");
    expect(trashUrl({ focus: 4 })).toBe("/trash?focus=4");
    expect(trashEntryUrl(3)).toBe("/trash/e/3");
    expect(trashEntryUrl(3, "/raw/")).toBe("/trash/e/3?path=%2Fraw");
  });
});

describe("trash sorting", () => {
  test("a header starts in its natural order and flips when chosen again", () => {
    const current = { sort: "deleted_at", order: "desc" } as const;
    expect(nextSort(current, "name")).toEqual({ sort: "name", order: "asc" });
    expect(nextSort(current, "size")).toEqual({ sort: "size", order: "desc" });
    expect(nextSort(current, "deleted_at")).toEqual({ sort: "deleted_at", order: "asc" });
    expect(nextSort({ sort: "type", order: "asc" }, "type").order).toBe("desc");
  });

  test("round-trips the remembered sort and rejects junk", () => {
    expect(parseStoredSort(formatStoredSort({ sort: "type", order: "asc" }))).toEqual({
      sort: "type",
      order: "asc",
    });
    expect(parseStoredSort("nope:asc")).toBeNull();
    expect(parseStoredSort("name:sideways")).toBeNull();
    expect(parseStoredSort(null)).toBeNull();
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

  test("recognizes basket query keys", () => {
    expect(isTrashQueryKey(["/api/v1/trash", { sort: "name" }])).toBe(true);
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
