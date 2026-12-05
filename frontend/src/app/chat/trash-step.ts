import type { TranslationKey } from "../i18n";
import type { BadgeTone } from "../type/ui";
import { DECLINED_CODE } from "./file-approval";
import type { JsonRecord } from "./types";
import { isRecord, numberValue, stringValue } from "./types";

/** Where one `trash` tool call stands, read from its tool status. */
export type TrashStepState = "working" | "done" | "declined" | "failed";
export type TrashAction = "delete" | "list" | "search" | "restore";

/** Items the card names before folding the rest into "+N more". */
export const TRASH_STEP_VISIBLE = 3;

export function trashStepState(
  status: string | null,
  errorCode: string | null = null,
): TrashStepState {
  const normalized = status?.toLowerCase() ?? "";
  if (normalized === "" || normalized === "running" || normalized === "pending") {
    return "working";
  }
  if (normalized === "ok" || normalized === "success" || normalized === "completed") {
    return "done";
  }
  // The person declined the change at its approval card: nothing changed.
  return errorCode === DECLINED_CODE ? "declined" : "failed";
}

export interface TrashStepItem {
  readonly name: string;
  readonly kind: string;
  readonly path: string;
  readonly parent: string;
  readonly entryId: number | null;
  readonly fileCount: number | null;
}

export interface TrashStepContent {
  readonly action: TrashAction;
  readonly items: readonly TrashStepItem[];
  /**
   * Entries a delete made, rows a list showed (locations included), or
   * matches a search found. "+N more" is this minus the items shown.
   */
  readonly count: number;
  readonly query: string | null;
  readonly path: string | null;
  readonly restoredPath: string | null;
  readonly restoredName: string | null;
  readonly renamed: boolean;
  /** A folder merged into one already at its path; some files may be renamed. */
  readonly merged: boolean;
  readonly renamedFiles: number;
  readonly fileId: number | null;
  /** Files and folders a delete set aside, across all its entries. */
  readonly deletedFiles: number;
  readonly deletedFolders: number;
  /** A delete by path (a file, or a folder with everything in it). */
  readonly byPath: boolean;
}

function readAction(value: unknown): TrashAction | null {
  return value === "delete" || value === "list" || value === "search" || value === "restore"
    ? value
    : null;
}

function parentOf(path: string): string {
  const parts = path.split("/").filter(Boolean);
  return parts.length <= 1 ? "/" : `/${parts.slice(0, -1).join("/")}`;
}

function readItems(value: unknown): TrashStepItem[] {
  if (!Array.isArray(value)) {
    return [];
  }
  return value.flatMap((item) => {
    if (!isRecord(item)) {
      return [];
    }
    const name = stringValue(item.name);
    const path = stringValue(item.original_path) ?? "";
    if (!name) {
      return [];
    }
    return [
      {
        name,
        kind: stringValue(item.kind) ?? "file",
        path,
        parent: stringValue(item.original_parent) ?? parentOf(path),
        entryId: numberValue(item.entry_id),
        fileCount: numberValue(item.file_count),
      },
    ];
  });
}

/** The action and its items, from the result data or the call arguments. */
export function readTrashStep(
  args: JsonRecord | null,
  data: JsonRecord | null,
): TrashStepContent {
  const action = readAction(data?.action) ?? readAction(args?.action) ?? "list";
  const items = readItems(action === "search" ? data?.hits : data?.entries);
  const restoredPath = stringValue(data?.restored_path);
  const base = numberValue(data?.entry_count) ?? numberValue(data?.count) ?? items.length;
  const locations = action === "list" ? (numberValue(data?.location_count) ?? 0) : 0;
  const count = Math.max(base + locations, items.length);
  return {
    action,
    items,
    count,
    query: stringValue(data?.query) ?? stringValue(args?.query),
    path: stringValue(data?.path) ?? stringValue(args?.path),
    restoredPath,
    restoredName: stringValue(data?.name),
    renamed: data?.renamed === true,
    merged:
      data?.kind === "folder" &&
      restoredPath !== null &&
      restoredPath === stringValue(data?.original_path),
    renamedFiles: numberValue(data?.renamed_files) ?? 0,
    fileId: numberValue(data?.file_id) ?? numberValue(args?.file_id),
    deletedFiles: numberValue(data?.deleted_files) ?? 0,
    deletedFolders: numberValue(data?.deleted_folders) ?? 0,
    byPath: stringValue(data?.by) === "path" || (args?.file_id == null && stringValue(args?.path) !== null),
  };
}

/** The card title for one action and state. */
export function trashStepTitle(
  content: TrashStepContent,
  state: TrashStepState,
): TranslationKey {
  if (state === "declined") {
    return "chat.trashStep.declinedTitle";
  }
  if (content.action === "delete") {
    if (state === "working") {
      // While it runs only the path is known; a name without an extension
      // reads as a folder ("… and everything in it").
      const folderLike =
        content.byPath && content.path !== null && !/\.[^./]+$/.test(content.path);
      return folderLike ? "chat.trashStep.settingFolder" : "chat.trashStep.setting";
    }
    if (state === "failed") {
      return "chat.trashStep.failedSet";
    }
    if (content.count > 1) {
      return "chat.trashStep.setMany";
    }
    return content.items[0]?.kind === "folder" ? "chat.trashStep.setFolder" : "chat.trashStep.setOne";
  }
  if (content.action === "restore") {
    if (state === "working") {
      return "chat.trashStep.restoring";
    }
    return state === "failed" ? "chat.trashStep.failedRestore" : "chat.trashStep.restored";
  }
  if (state === "working") {
    return "chat.trashStep.looking";
  }
  return state === "failed" ? "chat.trashStep.failedLook" : "chat.trashStep.looked";
}

export function trashStepBadge(
  content: TrashStepContent,
  state: TrashStepState,
): { readonly key: TranslationKey; readonly tone: BadgeTone } {
  if (state === "working") {
    return { key: "chat.trashStep.badgeWorking", tone: "ochre" };
  }
  if (state === "declined") {
    return { key: "chat.trashStep.badgeDeclined", tone: "neutral" };
  }
  if (state === "failed") {
    return { key: "chat.trashStep.badgeFailed", tone: "vermilion" };
  }
  if (content.action === "delete") {
    return { key: "chat.trashStep.badgeSet", tone: "moss" };
  }
  if (content.action === "restore") {
    return { key: "chat.trashStep.badgeRestored", tone: "moss" };
  }
  return { key: "chat.trashStep.badgeLooked", tone: "neutral" };
}

/** The basket at one original location with one entry scrolled to and marked. */
function focusedLocationLink(parent: string, entryId: number): string {
  const params = new URLSearchParams({ view: "location" });
  if (parent && parent !== "/") {
    params.set("loc", parent);
  }
  params.set("focus", String(entryId));
  return `/trash?${params.toString()}`;
}

/** Where the card's link goes: the basket (focused or searched) or the restored item. */
export function trashStepLink(content: TrashStepContent): string {
  if (content.action === "delete") {
    const [only] = content.items;
    if (content.count === 1 && only?.entryId) {
      return focusedLocationLink(only.parent, only.entryId);
    }
    return only?.entryId ? `/trash?view=recent&focus=${only.entryId}` : "/trash?view=recent";
  }
  if (content.action === "search" && content.query) {
    return `/trash?q=${encodeURIComponent(content.query)}`;
  }
  if (content.action === "list" && content.path && content.path !== "/") {
    return `/trash?${new URLSearchParams({ view: "location", loc: content.path }).toString()}`;
  }
  return "/trash";
}

/** Whether a finished call changed the basket and the Library (and their caches). */
export function trashStepChangesArchive(content: TrashStepContent, state: TrashStepState): boolean {
  return state === "done" && (content.action === "delete" || content.action === "restore");
}
