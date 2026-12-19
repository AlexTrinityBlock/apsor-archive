// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";

import type { TrashEntrySchema, TrashSearchHitSchema } from "../generated-apis-types/schemas";
import { insideOpenPath, rowFromEntry, rowFromHit, sortRows } from "./table-rows";

function entry(id: number, over: Partial<TrashEntrySchema> = {}): TrashEntrySchema {
  return {
    id,
    kind: "file",
    name: `file${id}.txt`,
    original_parent: "/",
    original_path: `/file${id}.txt`,
    size_bytes: id,
    file_count: 1,
    folder_count: 0,
    deleted_at: `2026-12-0${id}T10:00:00Z`,
    modified_at: `2026-11-0${id}T10:00:00Z`,
    deleted_by: "user",
    ref: String(id),
    ...over,
  } as TrashEntrySchema;
}

const names = (rows: readonly { name: string }[]) => rows.map((row) => row.name);

describe("sorting loaded matches", () => {
  const rows = [
    rowFromEntry(entry(1, { name: "banana.txt", original_parent: "/b" })),
    rowFromEntry(entry(2, { name: "Apple.txt", original_parent: "/a", mime_type: "application/pdf" })),
    rowFromEntry(entry(3, { name: "Cherry", kind: "folder", original_parent: "/a" })),
  ];

  test("names compare without case", () => {
    expect(names(sortRows(rows, { sort: "name", order: "asc" }))).toEqual([
      "Apple.txt",
      "banana.txt",
      "Cherry",
    ]);
    expect(names(sortRows(rows, { sort: "name", order: "desc" }))[0]).toBe("Cherry");
  });

  test("locations tie-break on name", () => {
    expect(names(sortRows(rows, { sort: "original_location", order: "asc" }))).toEqual([
      "Apple.txt",
      "Cherry",
      "banana.txt",
    ]);
  });

  test("dates, sizes, and types", () => {
    expect(names(sortRows(rows, { sort: "deleted_at", order: "desc" }))[0]).toBe("Cherry");
    expect(names(sortRows(rows, { sort: "size", order: "asc" }))[0]).toBe("banana.txt");
    expect(names(sortRows(rows, { sort: "type", order: "asc" }))[0]).toBe("Cherry");
    expect(names(sortRows(rows, { sort: "modified_at", order: "asc" }))[0]).toBe("banana.txt");
  });

  test("equal keys keep the incoming order in both directions", () => {
    const same = [1, 2, 3].map((id) => rowFromEntry(entry(id, { size_bytes: 5 })));
    expect(sortRows(same, { sort: "size", order: "asc" }).map((row) => row.key)).toEqual([
      "1",
      "2",
      "3",
    ]);
    expect(sortRows(same, { sort: "size", order: "desc" }).map((row) => row.key)).toEqual([
      "1",
      "2",
      "3",
    ]);
  });
});

describe("search hits", () => {
  test("an entry hit is a selectable entry row", () => {
    const hit = { kind: "entry", entry: entry(4), name: "x", original_path: "/x" } as TrashSearchHitSchema;
    const row = rowFromHit(hit);
    expect(row.selectable).toBe(true);
    expect(row.key).toBe("4");
  });

  test("a match inside a deleted folder is not selectable and names its location", () => {
    const hit = {
      kind: "file",
      entry: entry(5, { kind: "folder", name: "Trip" }),
      file_id: 9,
      name: "beach.jpg",
      original_path: "/Trip/Day1/beach.jpg",
      size_bytes: 12,
      mime_type: "image/jpeg",
    } as TrashSearchHitSchema;
    const row = rowFromHit(hit);
    expect(row.selectable).toBe(false);
    expect(row.location).toBe("/Trip/Day1");
    expect(row.key).toBe("in:5:f9");
    expect(row.sizeBytes).toBe(12);
  });
});

describe("opening a match inside a deleted folder", () => {
  const trip = entry(5, { kind: "folder", name: "Trip", original_path: "/Trip" });

  test("a folder opens itself; a file opens the folder that holds it", () => {
    const folder = rowFromHit({
      kind: "folder",
      entry: trip,
      name: "Day1",
      path: "/Day1",
      original_path: "/Trip/Day1",
    } as TrashSearchHitSchema);
    expect(insideOpenPath(folder)).toBe("/Day1");
    const file = rowFromHit({
      kind: "file",
      entry: trip,
      file_id: 9,
      name: "beach.jpg",
      original_path: "/Trip/Day1/beach.jpg",
    } as TrashSearchHitSchema);
    expect(insideOpenPath(file)).toBe("/Day1");
    const top = rowFromHit({
      kind: "file",
      entry: trip,
      file_id: 10,
      name: "map.png",
      original_path: "/Trip/map.png",
    } as TrashSearchHitSchema);
    expect(insideOpenPath(top)).toBe("/");
  });
});
