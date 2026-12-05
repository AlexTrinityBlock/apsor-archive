import { useCallback } from "react";
import { useQueryClient } from "@tanstack/react-query";

import { useToast } from "../../component/Toast";
import { restoreTrashEntry } from "../../generated-apis-types/trash/trash";
import type {
  LibraryDeleteResultSchema,
  TrashRestoreResultSchema,
} from "../../generated-apis-types/schemas";
import { useI18n } from "../../i18n";
import { invalidateLibraryQueries } from "../component/library-utils";

/** Query keys the paper basket reads; a move or an undo changes all of them. */
export const TRASH_QUERY_PREFIX = "/api/v1/trash";

function lastSegment(path: string): string {
  const parts = path.split("/").filter(Boolean);
  return parts[parts.length - 1] ?? path;
}

function folderOf(path: string, rootLabel: string): string {
  const parts = path.split("/").filter(Boolean);
  return parts.length <= 1 ? rootLabel : `/${parts.slice(0, -1).join("/")}`;
}

/** Restore the entries one after another; one failure never hides the rest. */
async function restoreEach(
  entryIds: readonly number[],
): Promise<{ restored: TrashRestoreResultSchema[]; failed: number }> {
  const restored: TrashRestoreResultSchema[] = [];
  let failed = 0;
  for (const entryId of entryIds) {
    try {
      restored.push(await restoreTrashEntry(entryId));
    } catch {
      failed += 1;
    }
  }
  return { restored, failed };
}

/**
 * After a File library move to the paper basket: one success toast with an
 * Undo action that restores every entry the move created, in order. Undo
 * reports how many came back, how many could not, and whether any returned
 * under a "(restored)" name, without guessing.
 */
export function useTrashUndo(): (
  result: LibraryDeleteResultSchema,
  message: string,
  singleName: string | null,
) => void {
  const { t, formatNumber } = useI18n();
  const toast = useToast();
  const queryClient = useQueryClient();

  return useCallback(
    (result, message, singleName) => {
      const invalidateTrash = () =>
        void queryClient.invalidateQueries({
          predicate: (query) =>
            typeof query.queryKey[0] === "string" &&
            query.queryKey[0].startsWith(TRASH_QUERY_PREFIX),
        });
      invalidateTrash();
      const entryIds = result.trash_entry_ids ?? [];
      if (entryIds.length === 0) {
        toast.success(message);
        return;
      }
      const undo = async () => {
        const { restored, failed } = await restoreEach(entryIds);
        invalidateLibraryQueries(queryClient, {
          paths: true,
          stats: true,
          timeline: true,
          search: true,
          fileIds: result.deleted_file_ids,
        });
        invalidateTrash();
        const renamed = restored.filter((item) => item.renamed).length;
        if (failed > 0) {
          const text =
            restored.length > 0
              ? t("library.trashToast.undoPartial", {
                  restored: formatNumber(restored.length),
                  failed: formatNumber(failed),
                })
              : t("library.trashToast.undoFailed", { count: formatNumber(failed) });
          toast.error(text);
          return;
        }
        const [only] = restored;
        if (restored.length === 1 && only) {
          if (only.renamed && only.restored_path !== only.original_path) {
            toast.info(
              t("trash.toast.restoredRenamed", {
                name: only.name,
                folder: folderOf(only.restored_path, t("library.breadcrumbs.root")),
                newName: lastSegment(only.restored_path),
              }),
            );
            return;
          }
          if (only.renamed) {
            toast.info(
              t("trash.toast.restoredMerged", {
                name: only.name,
                folder: folderOf(only.restored_path, t("library.breadcrumbs.root")),
                count: formatNumber(only.renamed_files ?? 0),
              }),
            );
            return;
          }
          toast.success(t("library.trashToast.undone", { name: singleName ?? only.name }));
          return;
        }
        const many = t("library.trashToast.undoneMany", {
          count: formatNumber(restored.length),
        });
        if (renamed > 0) {
          toast.info(
            `${many} ${t("library.trashToast.undoneRenamed", { count: formatNumber(renamed) })}`,
          );
          return;
        }
        toast.success(many);
      };
      toast.success(message, {
        action: {
          label: t("library.trashToast.undo"),
          onAction: () => void undo(),
        },
      });
    },
    [formatNumber, queryClient, t, toast],
  );
}
