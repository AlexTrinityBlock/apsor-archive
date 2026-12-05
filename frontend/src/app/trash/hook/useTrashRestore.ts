import { useCallback, useState } from "react";
import { useQueryClient, type QueryClient } from "@tanstack/react-query";
import { useNavigate } from "react-router-dom";

import { useToast } from "../../component/Toast";
import {
  restoreTrashEntry,
  restoreTrashFile,
} from "../../generated-apis-types/trash/trash";
import type { TrashRestoreResultSchema } from "../../generated-apis-types/schemas";
import { useApiErrorMessage, useI18n } from "../../i18n";
import { libraryFileUrl, libraryFolderUrl } from "../../../lib/library-url";
import { isTrashQueryKey, restoreMessage } from "../trash-rules";

/** Refresh every basket list, entry, search, and the totals. */
export function invalidateTrash(queryClient: QueryClient): void {
  void queryClient.invalidateQueries({
    predicate: (query) => isTrashQueryKey(query.queryKey),
  });
}

/** Restored or erased items change what the Library, search, and stats show. */
export function invalidateArchiveViews(queryClient: QueryClient): void {
  for (const key of ["/api/v1/paths", "/api/v1/stats", "/api/v1/timeline", "/api/v1/search"]) {
    void queryClient.invalidateQueries({ queryKey: [key] });
  }
}

export type RestoreTarget =
  | { readonly kind: "entry"; readonly id: number; readonly name: string }
  | { readonly kind: "file"; readonly id: number; readonly name: string };

export interface TrashRestoreState {
  readonly pendingKey: string | null;
  readonly errors: Readonly<Record<string, string>>;
  readonly restore: (target: RestoreTarget) => Promise<TrashRestoreResultSchema | null>;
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
  const { t } = useI18n();
  const errorMessage = useApiErrorMessage();
  const toast = useToast();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const [pendingKey, setPendingKey] = useState<string | null>(null);
  const [errors, setErrors] = useState<Readonly<Record<string, string>>>({});

  const restore = useCallback(
    async (target: RestoreTarget) => {
      const key = restoreKey(target);
      setPendingKey(key);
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
        const message = restoreMessage(result, t("library.breadcrumbs.root"));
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
        const show = message.key === "trash.toast.restoredRenamed" ? toast.info : toast.success;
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
        setPendingKey(null);
      }
    },
    [errorMessage, navigate, queryClient, t, toast],
  );

  return { pendingKey, errors, restore };
}
