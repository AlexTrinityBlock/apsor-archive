import type { AgentApprovalSchema } from "../generated-apis-types/schemas";
import { isRecord, numberValue, stringValue } from "./types";

/**
 * Approval previews of the librarian's library changes (`text_edit`,
 * `move_file_directory`, `trash` delete/restore, and `download_url`). The backend builds each
 * preview from a dry run of the same code that runs after approval, so the
 * card shows exactly what will happen. Paths and text are user content and are
 * never translated.
 */

/** The tools whose approvals use these cards. */
export const FILE_APPROVAL_TOOLS = [
  "text_edit",
  "move_file_directory",
  "trash",
  "download_url",
] as const;
export type FileApprovalTool = (typeof FILE_APPROVAL_TOOLS)[number];

/** The stable error code of a library change the person declined. */
export const DECLINED_CODE = "declined_by_user";

/** Where the approval cards send the person to change when the librarian asks. */
export const LIBRARIAN_ACCESS_LINK = "/settings#settings-librarian-access";

/** Folders and items a card names before folding the rest into "+N more". */
export const APPROVAL_VISIBLE = 3;

/** Lines of a new file's text shown on a create card. */
export const PREVIEW_LINES = 12;

/** Diff lines rendered on an edit card; the rest are counted, not drawn. */
export const DIFF_MAX_LINES = 400;

export function isFileApprovalTool(name: string | null | undefined): name is FileApprovalTool {
  return (FILE_APPROVAL_TOOLS as readonly (string | null | undefined)[]).includes(name);
}

export function isDeclined(errorCode: string | null | undefined): boolean {
  return errorCode === DECLINED_CODE;
}

function strings(value: unknown): string[] {
  return Array.isArray(value)
    ? value.flatMap((item) => (typeof item === "string" ? [item] : []))
    : [];
}

/** Text exactly as written, whitespace included (old_str / new_str). */
function rawString(value: unknown): string | null {
  return typeof value === "string" ? value : null;
}

function previewOf(approval: AgentApprovalSchema): Record<string, unknown> {
  return isRecord(approval.preview) ? approval.preview : {};
}

export interface WritePreview {
  readonly action: "create" | "edit";
  readonly path: string;
  readonly fileId: number | null;
  readonly nextVersion: number | null;
  readonly sizeBytes: number | null;
  readonly linesRemoved: number;
  readonly linesAdded: number;
  readonly oldStr: string;
  readonly newStr: string;
  readonly truncated: boolean;
  readonly foldersToCreate: readonly string[];
}

export function readWritePreview(approval: AgentApprovalSchema): WritePreview {
  const preview = previewOf(approval);
  const args = isRecord(approval.arguments) ? approval.arguments : {};
  return {
    action: stringValue(preview.action) === "create" ? "create" : "edit",
    path: stringValue(preview.path) ?? stringValue(args.path) ?? "",
    fileId: numberValue(preview.file_id) ?? numberValue(args.file_id),
    nextVersion: numberValue(preview.next_version),
    sizeBytes: numberValue(preview.size_bytes),
    linesRemoved: numberValue(preview.lines_removed) ?? 0,
    linesAdded: numberValue(preview.lines_added) ?? 0,
    oldStr: rawString(preview.old_str) ?? rawString(args.old_str) ?? "",
    newStr: rawString(preview.new_str) ?? rawString(args.new_str) ?? "",
    truncated: preview.old_str_truncated === true || preview.new_str_truncated === true,
    foldersToCreate: strings(preview.folders_to_create),
  };
}

export interface DiffLine {
  readonly sign: "-" | "+";
  readonly text: string;
}

/** The removed lines, then the added lines: a plain `−`/`+` block. */
export function diffLines(oldStr: string, newStr: string): DiffLine[] {
  const split = (value: string) => (value === "" ? [] : value.replace(/\n$/, "").split("\n"));
  return [
    ...split(oldStr).map((text) => ({ sign: "-" as const, text })),
    ...split(newStr).map((text) => ({ sign: "+" as const, text })),
  ];
}

export interface MovePreview {
  readonly kind: "file" | "folder";
  readonly fileId: number | null;
  readonly fromPath: string;
  readonly toPath: string;
  readonly files: number;
  readonly folders: number;
  readonly mergeInto: string | null;
  readonly foldersToCreate: readonly string[];
  /** Accounts (display names) that can see the files only after, or only before, the move. */
  readonly accessGained: readonly string[];
  readonly accessLost: readonly string[];
}

export function readMovePreview(approval: AgentApprovalSchema): MovePreview {
  const preview = previewOf(approval);
  const args = isRecord(approval.arguments) ? approval.arguments : {};
  return {
    kind: stringValue(preview.kind) === "folder" ? "folder" : "file",
    fileId: numberValue(preview.file_id) ?? numberValue(args.from_file_id),
    fromPath: stringValue(preview.from_path) ?? stringValue(args.from_path) ?? "",
    toPath: stringValue(preview.to_path) ?? stringValue(args.to_path) ?? "",
    files: numberValue(preview.files) ?? 0,
    folders: numberValue(preview.folders) ?? 0,
    mergeInto: stringValue(preview.merge_into),
    foldersToCreate: strings(preview.folders_to_create),
    accessGained: strings(preview.access_gained),
    accessLost: strings(preview.access_lost),
  };
}

export interface TrashPreviewItem {
  readonly kind: "file" | "folder";
  readonly name: string;
  readonly path: string;
  readonly fileId: number | null;
  readonly fileCount: number | null;
}

export interface TrashDeletePreview {
  readonly action: "delete";
  readonly files: number;
  readonly folders: number;
  readonly items: readonly TrashPreviewItem[];
  /** Every basket entry the change makes (`items` lists the first ones). */
  readonly itemCount: number;
}

export interface TrashRestorePreview {
  readonly action: "restore";
  readonly ref: string;
  readonly kind: "file" | "folder";
  readonly name: string;
  readonly originalPath: string;
  readonly restoredPath: string;
  readonly renamed: boolean;
  readonly renamedFiles: number;
}

export type TrashPreview = TrashDeletePreview | TrashRestorePreview;

function readTrashItems(value: unknown): TrashPreviewItem[] {
  if (!Array.isArray(value)) {
    return [];
  }
  return value.flatMap((item) => {
    if (!isRecord(item)) {
      return [];
    }
    const path = stringValue(item.original_path) ?? "";
    const name = stringValue(item.name) ?? path.split("/").filter(Boolean).pop() ?? "";
    if (!name) {
      return [];
    }
    return [
      {
        kind: stringValue(item.kind) === "folder" ? ("folder" as const) : ("file" as const),
        name,
        path,
        fileId: numberValue(item.file_id),
        fileCount: numberValue(item.file_count),
      },
    ];
  });
}

export function readTrashPreview(approval: AgentApprovalSchema): TrashPreview {
  const preview = previewOf(approval);
  const args = isRecord(approval.arguments) ? approval.arguments : {};
  const action = stringValue(preview.action) ?? stringValue(args.action);
  if (action === "restore") {
    const originalPath = stringValue(preview.original_path) ?? "";
    return {
      action: "restore",
      ref: stringValue(preview.ref) ?? stringValue(args.id) ?? "",
      kind: stringValue(preview.kind) === "folder" ? "folder" : "file",
      name: stringValue(preview.name) ?? "",
      originalPath,
      restoredPath: stringValue(preview.restored_path) ?? originalPath,
      renamed: preview.renamed === true,
      renamedFiles: numberValue(preview.renamed_files) ?? 0,
    };
  }
  const items = readTrashItems(preview.items);
  return {
    action: "delete",
    files: numberValue(preview.files) ?? items.length,
    folders: numberValue(preview.folders) ?? 0,
    items,
    itemCount: Math.max(numberValue(preview.item_count) ?? 0, items.length),
  };
}

export interface DownloadPreview {
  readonly url: string;
  readonly host: string;
  readonly fileName: string;
  readonly targetPath: string;
  /** No name was requested, so the website's name may replace `fileName`. */
  readonly nameFromServer: boolean;
  readonly maxBytes: number | null;
}

/** A `download_url` approval (`mode: "url_download"`): what is fetched, and where it goes. */
export function readDownloadPreview(approval: AgentApprovalSchema): DownloadPreview {
  const preview = previewOf(approval);
  const args = isRecord(approval.arguments) ? approval.arguments : {};
  const targetPath = stringValue(preview.target_path) ?? "";
  return {
    url: stringValue(preview.url) ?? stringValue(args.url) ?? "",
    host: stringValue(preview.host) ?? "",
    fileName:
      stringValue(preview.file_name) ??
      stringValue(args.file_name) ??
      (targetPath ? baseName(targetPath) : ""),
    targetPath,
    nameFromServer: preview.name_from_server === true,
    maxBytes: numberValue(preview.max_bytes),
  };
}

/** The last segment of a path (a file or folder name). */
export function baseName(path: string): string {
  const parts = path.split("/").filter(Boolean);
  return parts[parts.length - 1] ?? path;
}
