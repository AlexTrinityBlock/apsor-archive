import type { TranslationKey } from "../i18n";
import type { BadgeTone } from "../type/ui";
import { DECLINED_CODE } from "./file-approval";
import type { JsonRecord } from "./types";
import { isRecord, numberValue, stringValue } from "./types";

/**
 * Where one `move_file_directory` call stands. `refused` is a move the
 * backend turned down before anything changed (a taken name, a folder into
 * itself); `failed` is any other error; `declined` is the person's rejection.
 */
export type MoveStepState = "working" | "done" | "refused" | "declined" | "failed";

/** Folders and taken names the card lists before "+N more". */
export const MOVE_STEP_FOLDERS_VISIBLE = 3;
export const MOVE_STEP_COLLISIONS_VISIBLE = 5;

/** The refusal codes the card explains in one line. */
const REFUSAL_LINES: Readonly<Record<string, TranslationKey>> = {
  move_destination_is_file: "chat.moveStep.destinationIsFile",
  move_destination_is_folder: "chat.moveStep.destinationIsFolder",
  move_into_itself: "chat.moveStep.intoItself",
  move_onto_ancestor: "chat.moveStep.ontoAncestor",
  move_same_path: "chat.moveStep.samePath",
  move_root: "chat.moveStep.root",
  move_source_missing: "chat.moveStep.sourceMissing",
  move_extension_change: "chat.moveStep.extensionChange",
  move_shared_folder_merge: "chat.moveStep.sharedMerge",
  move_too_large: "chat.moveStep.tooLarge",
  move_busy: "chat.moveStep.busy",
  approval_stale: "chat.moveStep.stale",
};

const NAME_TAKEN = "move_name_taken";

export function moveStepState(status: string | null, errorCode: string | null): MoveStepState {
  const normalized = status?.toLowerCase() ?? "";
  if (normalized === "" || normalized === "running" || normalized === "pending") {
    return "working";
  }
  if (normalized === "ok" || normalized === "success" || normalized === "completed") {
    return "done";
  }
  if (errorCode === DECLINED_CODE) {
    return "declined";
  }
  if (errorCode === NAME_TAKEN || (errorCode !== null && errorCode in REFUSAL_LINES)) {
    return "refused";
  }
  return "failed";
}

export interface MoveStepContent {
  readonly kind: "file" | "folder";
  readonly fromPath: string;
  readonly toPath: string;
  readonly fileId: number | null;
  readonly movedFiles: number;
  readonly movedFolders: number;
  readonly mergeInto: string | null;
  readonly createdFolders: readonly string[];
  readonly createdFolderCount: number;
  readonly collisions: readonly string[];
  /** Every taken name; `collisions` lists the first ones. */
  readonly collisionCount: number;
  /** Accounts that can see the files now, or no longer, through a shared folder. */
  readonly accessGained: readonly string[];
  readonly accessLost: readonly string[];
}

function strings(value: unknown): string[] {
  return Array.isArray(value)
    ? value.flatMap((item) => (typeof item === "string" ? [item] : []))
    : [];
}

/** The move, from the result data or (while running or failed) the call arguments. */
export function readMoveStep(args: JsonRecord | null, data: JsonRecord | null): MoveStepContent {
  const created = strings(data?.created_folders);
  const collisions = isRecord(data) ? strings(data.collisions) : [];
  return {
    kind: stringValue(data?.kind) === "folder" ? "folder" : "file",
    fromPath: stringValue(data?.from_path) ?? stringValue(args?.from_path) ?? "",
    toPath: stringValue(data?.to_path) ?? stringValue(args?.to_path) ?? "",
    fileId: numberValue(data?.file_id) ?? numberValue(args?.from_file_id),
    movedFiles: numberValue(data?.moved_files) ?? 0,
    movedFolders: numberValue(data?.moved_folders) ?? 0,
    mergeInto: stringValue(data?.merge_into),
    createdFolders: created,
    createdFolderCount: Math.max(numberValue(data?.created_folder_count) ?? 0, created.length),
    collisions,
    collisionCount: Math.max(numberValue(data?.collision_count) ?? 0, collisions.length),
    accessGained: strings(data?.access_gained),
    accessLost: strings(data?.access_lost),
  };
}

/** The card title for one state. */
export function moveStepTitle(content: MoveStepContent, state: MoveStepState): TranslationKey {
  if (state === "working") {
    return "chat.moveStep.moving";
  }
  if (state === "refused" || state === "declined") {
    return "chat.moveStep.notMoved";
  }
  if (state === "failed") {
    return "chat.moveStep.failed";
  }
  if (content.kind === "file") {
    return "chat.moveStep.movedFile";
  }
  return content.movedFiles > 0 ? "chat.moveStep.movedFolder" : "chat.moveStep.movedEmptyFolder";
}

export function moveStepBadge(state: MoveStepState): {
  readonly key: TranslationKey;
  readonly tone: BadgeTone;
} {
  switch (state) {
    case "working":
      return { key: "chat.moveStep.badgeWorking", tone: "ochre" };
    case "done":
      return { key: "chat.moveStep.badgeMoved", tone: "moss" };
    case "refused":
      return { key: "chat.moveStep.badgeNotMoved", tone: "ochre" };
    case "declined":
      return { key: "chat.approval.files.declined", tone: "neutral" };
    default:
      return { key: "chat.moveStep.badgeFailed", tone: "vermilion" };
  }
}

/** The one line that explains a refusal other than taken names, if known. */
export function moveRefusalLine(errorCode: string | null): TranslationKey | null {
  return errorCode ? (REFUSAL_LINES[errorCode] ?? null) : null;
}

export function isNameTaken(errorCode: string | null): boolean {
  return errorCode === NAME_TAKEN;
}
