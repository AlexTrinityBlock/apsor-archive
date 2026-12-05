import { useCallback } from "react";
import { useQueryClient } from "@tanstack/react-query";

import { useToast } from "../../component/Toast";
import { restoreTrashEntry } from "../../generated-apis-types/trash/trash";
import type { LibraryDeleteResultSchema } from "../../generated-apis-types/schemas";
import { useI18n } from "../../i18n";
import { invalidateLibraryQueries } from "../component/library-utils";

/** Query keys the paper basket reads; a move or an undo changes all of them. */
export const TRASH_QUERY_PREFIX = "/api/v1/trash";

/**
 * After a File library move to the paper basket: one success toast with an
 * Undo action that restores every entry the move created. Undo reports the
 * entries that came back, and the ones that could not, without guessing.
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
      void queryClient.invalidateQueries({
        predicate: (query) =>
          typeof query.queryKey[0] === "string" &&
          query.queryKey[0].startsWith(TRASH_QUERY_PREFIX),
      });
      const entryIds = result.trash_entry_ids ?? [];
      if (entryIds.length === 0) {
        toast.success(message);
        return;
      }
      const undo = async () => {
        const outcomes = await Promise.allSettled(
          entryIds.map((entryId) => restoreTrashEntry(entryId)),
        );
        const restored = outcomes.flatMap((outcome) =>
          outcome.status === "fulfilled" ? [outcome.value] : [],
        );
        const failed = outcomes.length - restored.length;
        invalidateLibraryQueries(queryClient, {
          paths: true,
          stats: true,
          timeline: true,
          search: true,
          fileIds: result.deleted_file_ids,
        });
        void queryClient.invalidateQueries({
          predicate: (query) =>
            typeof query.queryKey[0] === "string" &&
            query.queryKey[0].startsWith(TRASH_QUERY_PREFIX),
        });
        if (failed > 0) {
          toast.error(
            t("library.trashToast.undoFailed", { count: formatNumber(failed) }),
          );
          return;
        }
        const [only] = restored;
        if (restored.length === 1 && only) {
          toast.success(
            only.renamed
              ? t("trash.toast.restoredRenamed", {
                  name: only.name,
                  folder: parentFolder(only.original_path),
                  newName: baseName(only.restored_path),
                })
              : t("library.trashToast.undone", { name: singleName ?? only.name }),
          );
          return;
        }
        toast.success(
          t("library.trashToast.undoneMany", {
            count: formatNumber(restored.length),
          }),
        );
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

function baseName(path: string): string {
  const parts = path.split("/").filter(Boolean);
  return parts[parts.length - 1] ?? path;
}

function parentFolder(path: string): string {
  const parts = path.split("/").filter(Boolean);
  return parts.length <= 1 ? "/" : `/${parts.slice(0, -1).join("/")}`;
}
