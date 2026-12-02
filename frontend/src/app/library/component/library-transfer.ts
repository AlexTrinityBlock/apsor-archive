import { copyFile, moveFile } from "../../generated-apis-types/files/files";
import { copyFolder, moveFolder } from "../../generated-apis-types/folders/folders";
import { copySharedItem } from "../../generated-apis-types/shares/shares";
import type { SharedClipboardItem } from "./library-clipboard";
import type { LibraryItemRef } from "./library-drag";
import type { FileOperationMode } from "./library-utils";

export interface TransferEntry {
  readonly item: LibraryItemRef;
  readonly targetPath: string;
}

export interface TransferFailure {
  readonly item: LibraryItemRef;
  readonly error: unknown;
}

export interface TransferResult {
  readonly succeeded: readonly LibraryItemRef[];
  readonly failures: readonly TransferFailure[];
  /** Ids of moved files (unchanged) and of new file copies, for invalidation. */
  readonly fileIds: readonly number[];
}

/**
 * Move or copy own files and folders, one generated call at a time, so the
 * server's own checks (owner scope, name collisions, a folder into its own
 * subtree, copy size bounds) decide each item. A failure never stops the rest;
 * every successful item stays done.
 */
export async function runTransfer(
  entries: readonly TransferEntry[],
  mode: FileOperationMode,
): Promise<TransferResult> {
  const succeeded: LibraryItemRef[] = [];
  const failures: TransferFailure[] = [];
  const fileIds: number[] = [];
  for (const { item, targetPath } of entries) {
    try {
      if (item.kind === "file") {
        const result =
          mode === "move"
            ? await moveFile(item.fileId, { path: targetPath })
            : await copyFile(item.fileId, { path: targetPath });
        fileIds.push(result.id);
      } else if (mode === "move") {
        await moveFolder({ path: item.path, target_path: targetPath });
      } else {
        await copyFolder({ path: item.path, target_path: targetPath });
      }
      succeeded.push(item);
    } catch (error) {
      failures.push({ item, error });
    }
  }
  return { succeeded, failures, fileIds };
}

export interface SharedCopyResult {
  readonly pasted: number;
  /** Durable ingest jobs queued for the copies. */
  readonly queued: number;
  readonly errors: readonly unknown[];
}

/** Copy shared items into the own archive; the server re-ingests each copy. */
export async function copySharedEntries(
  entries: readonly { readonly item: SharedClipboardItem; readonly targetPath: string }[],
): Promise<SharedCopyResult> {
  let pasted = 0;
  let queued = 0;
  const errors: unknown[] = [];
  for (const { item, targetPath } of entries) {
    try {
      const result = await copySharedItem(
        item.shareId,
        item.kind === "file"
          ? { file_id: item.fileId, target_path: targetPath }
          : { path: item.path, target_path: targetPath },
      );
      queued += result.job_ids.length;
      pasted += 1;
    } catch (error) {
      errors.push(error);
    }
  }
  return { pasted, queued, errors };
}
