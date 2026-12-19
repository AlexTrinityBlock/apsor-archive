// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";

import {
  beginLibraryDrag,
  canDropAny,
  currentLibraryDrag,
  decodeDragItems,
  dragItemsFrom,
  dropBlockReason,
  encodeDragItems,
  endLibraryDrag,
  planDrop,
  type LibraryItemRef,
} from "./library-drag";

const note: LibraryItemRef = {
  source: "own",
  kind: "file",
  fileId: 4,
  name: "note.md",
  path: "/docs/note.md",
};
const trip: LibraryItemRef = { source: "own", kind: "folder", name: "trip", path: "/docs/trip" };

describe("dropBlockReason", () => {
  test("an item cannot drop into the folder it already lives in", () => {
    expect(dropBlockReason(note, "/docs")).toBe("here");
    expect(dropBlockReason(trip, "/docs")).toBe("here");
  });

  test("a folder cannot drop into itself or its subtree", () => {
    expect(dropBlockReason(trip, "/docs/trip")).toBe("inside");
    expect(dropBlockReason(trip, "/docs/trip/day1")).toBe("inside");
    expect(dropBlockReason(trip, "/docs/trip-2")).toBeNull();
  });

  test("ancestors and siblings are valid targets", () => {
    expect(dropBlockReason(note, "/")).toBeNull();
    expect(dropBlockReason(note, "/docs/trip")).toBeNull();
    expect(dropBlockReason(trip, "/")).toBeNull();
  });
});

describe("planDrop", () => {
  test("splits a multi-selection into movable and blocked items", () => {
    const plan = planDrop([note, trip], "/docs/trip");
    expect(plan.movable).toEqual([note]);
    expect(plan.blocked).toEqual([trip]);
    expect(canDropAny([note, trip], "/docs/trip")).toBe(true);
    expect(canDropAny([note, trip], "/docs")).toBe(false);
  });
});

describe("dragItemsFrom", () => {
  test("never drags a system folder, alone or in a selection", () => {
    const locked: LibraryItemRef = {
      source: "own",
      kind: "folder",
      name: "Downloads",
      path: "/Downloads",
      locked: true,
    };
    expect(dragItemsFrom(locked, [locked, note])).toEqual([note]);
    expect(dragItemsFrom(locked, [])).toEqual([]);
  });

  test("dragging a selected item carries the whole selection", () => {
    expect(dragItemsFrom(note, [trip, note])).toEqual([trip, note]);
  });

  test("dragging an unselected item carries only that item", () => {
    const other: LibraryItemRef = { ...note, fileId: 5, name: "b.md", path: "/docs/b.md" };
    expect(dragItemsFrom(other, [trip, note])).toEqual([other]);
  });
});

describe("drag payload", () => {
  test("round-trips through the drag data string", () => {
    expect(decodeDragItems(encodeDragItems([note, trip]))).toEqual([note, trip]);
  });

  test("rejects malformed or foreign payloads", () => {
    expect(decodeDragItems("not json")).toBeNull();
    expect(decodeDragItems("[]")).toBeNull();
    expect(decodeDragItems(JSON.stringify([{ ...note, source: "shared" }]))).toBeNull();
    expect(decodeDragItems(JSON.stringify([{ ...note, fileId: -1 }]))).toBeNull();
    expect(decodeDragItems(JSON.stringify([{ ...trip, path: "relative" }]))).toBeNull();
  });

  test("the module slot holds the items only while a drag runs", () => {
    beginLibraryDrag([note]);
    expect(currentLibraryDrag()).toEqual([note]);
    endLibraryDrag();
    expect(currentLibraryDrag()).toBeNull();
  });
});
