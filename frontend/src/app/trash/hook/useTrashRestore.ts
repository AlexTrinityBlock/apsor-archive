import { useCallback, useState } from "react";
import { useQueryClient, type QueryClient } from "@tanstack/react-query";
import { useNavigate } from "react-router-dom";

import { useToast } from "../../component/Toast";
import {
  restoreTrashEntries,
  restoreTrashEntry,
  restoreTrashFile,
} from "../../generated-apis-types/trash/trash";
import type { TrashRestoreResultSchema } from "../../generated-apis-types/schemas";
import { errorCodeKey, useApiErrorMessage, useI18n } from "../../i18n";
import { libraryFileUrl, libraryFolderUrl } from "../../../lib/library-url";
import { chunk } from "../selection";
import { isArchiveViewQueryKey, isTrashQueryKey, restoreMessage } from "../trash-rules";

/** The most entries one batch request may carry. */
export const TRASH_BATCH_SIZE = 200;

/** Refresh every basket list, entry, search, and the totals. */
export function invalidateTrash(queryClient: QueryClient): void {
  void queryClient.invalidateQueries({
    predicate: (query) => isTrashQueryKey(query.queryKey),
  });
}

/**
 * Restored or erased items change what the Library, search, stats, and every
 * open file (detail and chunks) show.
 */
export function invalidateArchiveViews(queryClient: QueryClient): void {
  void queryClient.invalidateQueries({
    predicate: (query) => isArchiveViewQueryKey(query.queryKey),
  });
}

export type RestoreTarget =
  | { readonly kind: "entry"; readonly id: number; readonly name: string }
  | { readonly kind: "file"; readonly id: number; readonly name: string };

export interface TrashRestoreState {
  /** Restores still running, by restoreKey: each row shows its own state. */
  readonly pendingKeys: ReadonlySet<string>;
  readonly errors: Readonly<Record<string, string>>;
  readonly restore: (target: RestoreTarget) => Promise<TrashRestoreResultSchema | null>;
  /** Restore several entries at once, in batches; the failed ones keep a row error. */
  readonly restoreMany: (
    targets: readonly { readonly id: number; readonly name: string }[],
  ) => Promise<BatchRestoreOutcome>;
}

export interface BatchRestoreOutcome {
  readonly restored: readonly number[];
  readonly failed: readonly number[];
}

interface BatchItem {
  readonly id: number;
  readonly status: "restored" | "renamed" | "missing" | "failed";
  readonly renamed_count?: number | null;
  readonly error?: string | null;
}

/** Split one batch response: what is no longer in the basket, how many came back renamed, what failed. */
function sortBatchResults(results: readonly BatchItem[]) {
  const restored: number[] = [];
  const failed: BatchItem[] = [];
  let renamed = 0;
  for (const item of results) {
    if (item.status === "failed") {
      failed.push(item);
      continue;
    }
    // A missing entry is already gone from the basket: nothing left to retry.
    restored.push(item.id);
    if (item.status === "renamed" || (item.renamed_count ?? 0) > 0) {
      renamed += 1;
    }
  }
  return { restored, failed, renamed };
}

export function restoreKey(target: Pick<RestoreTarget, "kind" | "id">): string {
  return `${target.kind}:${target.id}`;
}

/**
 * Restore one basket entry or one file out of a folder entry. Success says
 * where it landed (renamed or not) with an Open action; failure stays inline
 * on the row so the person can try again.
 */
export function useTrashRestore(): TrashRestoreState {
  const { t, formatNumber } = useI18n();
  const errorMessage = useApiErrorMessage();
  const toast = useToast();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const [pendingKeys, setPendingKeys] = useState<ReadonlySet<string>>(() => new Set());
  const [errors, setErrors] = useState<Readonly<Record<string, string>>>({});

  const restore = useCallback(
    async (target: RestoreTarget) => {
      const key = restoreKey(target);
      setPendingKeys((current) => new Set(current).add(key));
      setErrors((current) => {
        const next = { ...current };
        delete next[key];
        return next;
      });
      try {
        const result =
          target.kind === "entry"
            ? await restoreTrashEntry(target.id)
            : await restoreTrashFile(target.id);
        const message = restoreMessage(result, t("library.breadcrumbs.root"), formatNumber);
        const text = [
          t(message.key, message.values),
          message.foldersRecreated ? t("trash.toast.foldersRecreated") : null,
        ]
          .filter(Boolean)
          .join(" ");
        const destination =
          result.kind === "file" && result.file_id
            ? libraryFileUrl(result.file_id)
            : libraryFolderUrl(result.restored_path);
        const show = message.renamed ? toast.info : toast.success;
        show(text, {
          action: { label: t("trash.toast.open"), onAction: () => navigate(destination) },
        });
        invalidateTrash(queryClient);
        invalidateArchiveViews(queryClient);
        return result;
      } catch (error) {
        setErrors((current) => ({
          ...current,
          [key]: t("trash.row.restoreError", {
            name: target.name,
            detail: errorMessage(error, "library.errors.generic"),
          }),
        }));
        return null;
      } finally {
        setPendingKeys((current) => {
          const next = new Set(current);
          next.delete(key);
          return next;
        });
      }
    },
    [errorMessage, formatNumber, navigate, queryClient, t, toast],
  );

  const restoreMany = useCallback(
    async (targets: readonly { readonly id: number; readonly name: string }[]) => {
      const keys = targets.map((target) => restoreKey({ kind: "entry", id: target.id }));
      const names = new Map(targets.map((target) => [target.id, target.name] as const));
      setPendingKeys((current) => new Set([...current, ...keys]));
      setErrors((current) => {
        const next = { ...current };
        for (const key of keys) {
          delete next[key];
        }
        return next;
      });
      const restored: number[] = [];
      const failed: number[] = [];
      let renamed = 0;
      const problems: Record<string, string> = {};
      const describe = (id: number, detail: string) => {
        problems[restoreKey({ kind: "entry", id })] = t("trash.row.restoreError", {
          name: names.get(id) ?? "",
          detail,
        });
      };
      for (const ids of chunk(
        targets.map((target) => target.id),
        TRASH_BATCH_SIZE,
      )) {
        try {
          const response = await restoreTrashEntries({ entry_ids: ids });
          const outcome = sortBatchResults(response.results);
          restored.push(...outcome.restored);
          renamed += outcome.renamed;
          for (const item of outcome.failed) {
            failed.push(item.id);
            const key = errorCodeKey(item.error);
            describe(item.id, key ? t(key) : errorMessage(null, "library.errors.generic"));
          }
        } catch (error) {
          for (const id of ids) {
            failed.push(id);
            describe(id, errorMessage(error, "library.errors.generic"));
          }
        }
      }
      if (restored.length > 0) {
        toast.success(
          renamed > 0
            ? t("trash.toast.restoredManyRenamed", {
                count: formatNumber(restored.length),
                renamed: formatNumber(renamed),
              })
            : t("trash.toast.restoredMany", { count: formatNumber(restored.length) }),
        );
      }
      if (failed.length > 0) {
        toast.error(t("trash.toast.restoreSomeFailed", { failed: formatNumber(failed.length) }));
      }
      setErrors((current) => ({ ...current, ...problems }));
      setPendingKeys((current) => {
        const next = new Set(current);
        for (const key of keys) {
          next.delete(key);
        }
        return next;
      });
      invalidateTrash(queryClient);
      invalidateArchiveViews(queryClient);
      return { restored, failed };
    },
    [errorMessage, formatNumber, queryClient, t, toast],
  );

  return { pendingKeys, errors, restore, restoreMany };
}
