/**
 * The rows the paper basket table shows: whole basket entries, plus (in a
 * name search) matches inside deleted folders. Pure, so sorting and the row
 * model are tested without React.
 */
import type { TrashEntrySchema, TrashSearchHitSchema } from "../generated-apis-types/schemas";
import { extensionOf, itemType } from "./item-type";
import type { TrashSortState } from "./trash-rules";

export interface TrashTableRow {
  /** Selection and DOM key. */
  readonly key: string;
  /** Only real basket entries can be selected, restored, or erased. */
  readonly selectable: boolean;
  readonly kind: "file" | "folder";
  readonly name: string;
  readonly location: string;
  readonly deletedAt: string;
  readonly modifiedAt: string | null;
  readonly sizeBytes: number;
  readonly mimeType: string | null;
  /** The basket entry (the hit's own entry for a match inside a folder). */
  readonly entry: TrashEntrySchema;
  /** Set for a match inside a deleted folder entry; the path is relative to it. */
  readonly inside: { readonly path: string | null } | null;
}

export function entryRowKey(entryId: number): string {
  return String(entryId);
}

export function rowFromEntry(entry: TrashEntrySchema): TrashTableRow {
  return {
    key: entryRowKey(entry.id),
    selectable: true,
    kind: entry.kind,
    name: entry.name,
    location: entry.original_parent,
    deletedAt: entry.deleted_at,
    modifiedAt: entry.modified_at ?? null,
    sizeBytes: entry.size_bytes,
    mimeType: entry.mime_type ?? null,
    entry,
    inside: null,
  };
}

function pathSegmentsOf(path: string): string[] {
  return path.split("/").filter(Boolean);
}

function parentOf(path: string): string {
  const segments = path.split("/").filter(Boolean);
  return segments.length <= 1 ? "/" : `/${segments.slice(0, -1).join("/")}`;
}

export function rowFromHit(hit: TrashSearchHitSchema): TrashTableRow {
  if (hit.kind === "entry") {
    return rowFromEntry(hit.entry);
  }
  const isFile = hit.kind === "file";
  const target = isFile ? `f${hit.file_id ?? ""}` : `d${hit.path ?? ""}`;
  return {
    key: `in:${hit.entry.id}:${target}`,
    selectable: false,
    kind: isFile ? "file" : "folder",
    name: hit.name,
    location: parentOf(hit.original_path),
    deletedAt: hit.entry.deleted_at,
    modifiedAt: null,
    sizeBytes: hit.size_bytes ?? 0,
    mimeType: hit.mime_type ?? null,
    entry: hit.entry,
    inside: { path: hit.path ?? null },
  };
}

function compareText(a: string, b: string): number {
  const x = a.toLowerCase();
  const y = b.toLowerCase();
  if (x === y) {
    return 0;
  }
  return x < y ? -1 : 1;
}

function compareTime(a: string | null, b: string | null): number {
  // A missing date sorts as the oldest.
  const at = a === null ? 0 : Date.parse(a);
  const bt = b === null ? 0 : Date.parse(b);
  return at - bt;
}

function typeKey(row: TrashTableRow): string {
  if (row.kind === "folder") {
    return "0";
  }
  return `1\u0000${(row.mimeType ?? "").toLowerCase()}\u0000${extensionOf(row.name)}`;
}

/** Search matches arrive by relevance; sorting them happens here. */
export function sortRows(
  rows: readonly TrashTableRow[],
  { sort, order }: TrashSortState,
): TrashTableRow[] {
  const direction = order === "asc" ? 1 : -1;
  const compare = (a: TrashTableRow, b: TrashTableRow): number => {
    switch (sort) {
      case "name":
        return compareText(a.name, b.name);
      case "original_location":
        return compareText(a.location, b.location) || compareText(a.name, b.name);
      case "size":
        return a.sizeBytes - b.sizeBytes;
      case "type":
        return compareText(typeKey(a), typeKey(b)) || compareText(a.name, b.name);
      case "modified_at":
        return compareTime(a.modifiedAt, b.modifiedAt);
      case "deleted_at":
        return compareTime(a.deletedAt, b.deletedAt);
    }
  };
  return rows
    .map((row, index) => ({ row, index }))
    .sort((a, b) => direction * compare(a.row, b.row) || a.index - b.index)
    .map(({ row }) => row);
}

/** The item type of a row, for display. */
export function rowItemType(row: TrashTableRow) {
  return itemType(row.kind, row.mimeType, row.name);
}

/**
 * The folder, relative to the deleted folder entry, that holds a match found
 * inside it: where the entry page should open to show the match.
 */
export function insideOpenPath(row: TrashTableRow): string {
  if (!row.inside) {
    return "/";
  }
  const own = row.inside.path;
  let relative = own;
  if (relative === null) {
    const base = pathSegmentsOf(row.entry.original_path);
    const full = [...pathSegmentsOf(row.location), row.name];
    const inside = base.every((segment, index) => full[index] === segment);
    relative = inside ? `/${full.slice(base.length).join("/")}` : null;
  }
  if (relative === null) {
    return "/";
  }
  return row.kind === "file" ? parentOf(relative) : relative;
}
