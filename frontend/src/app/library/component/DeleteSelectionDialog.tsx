import type { FormEvent } from "react";
import { useQueryClient } from "@tanstack/react-query";

import type {
  DirectorySchema,
  LibraryDeleteResultSchema,
  PathFileSchema,
} from "../../generated-apis-types/schemas";
import { useDeleteLibrarySelection } from "../../generated-apis-types/files/files";
import { Button } from "../../component/Button";
import { Icon } from "../../component/Icon";
import { useI18n } from "../../i18n";
import { useTrashUndo } from "../hook/useTrashUndo";
import { LibraryDialog } from "./LibraryDialog";
import { describeError, invalidateLibraryQueries } from "./library-utils";

const FOLDER_PREVIEW_LIMIT = 5;

interface DeleteSelectionDialogProps {
  readonly files: readonly PathFileSchema[];
  // The current folder is named by its path alone; its id is not needed to delete it.
  readonly folders: readonly Omit<DirectorySchema, "id">[];
  readonly onClose: () => void;
  readonly onDeleted: (result: LibraryDeleteResultSchema) => void;
}

/**
 * Confirms moving a selection to the paper basket in one atomic step. Each
 * selected file or folder becomes its own basket item, and the toast offers
 * Undo, so no acknowledgement is needed: nothing is erased.
 */
export function DeleteSelectionDialog({
  files,
  folders,
  onClose,
  onDeleted,
}: DeleteSelectionDialogProps) {
  const { t, formatNumber } = useI18n();
  const queryClient = useQueryClient();
  const announce = useTrashUndo();

  const hasFolders = folders.length > 0;
  const total = files.length + folders.length;

  const deleteMutation = useDeleteLibrarySelection({
    mutation: {
      onSuccess: (result) => {
        const moved = result.trash_entry_ids?.length ?? 0;
        const single = files.length + folders.length === 1;
        const singleName = single ? (files[0]?.file_name ?? folders[0]?.name ?? null) : null;
        announce(
          result,
          t(
            moved === 1
              ? "library.batchDelete.deletedToastOne"
              : "library.batchDelete.deletedToastOther",
            { count: formatNumber(moved) },
          ),
          singleName,
        );
        invalidateLibraryQueries(queryClient, {
          paths: true,
          stats: true,
          timeline: true,
          search: true,
          fileIds: result.deleted_file_ids,
        });
        onDeleted(result);
      },
    },
  });

  const pending = deleteMutation.isPending;
  const error = deleteMutation.error ? describeError(deleteMutation.error) : null;
  const canSubmit = total > 0;

  const handleSubmit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (pending || !canSubmit) {
      return;
    }
    deleteMutation.mutate({
      data: {
        file_ids: files.map((file) => file.file_id),
        folder_paths: folders.map((folder) => folder.path),
      },
    });
  };

  return (
    <LibraryDialog
      eyebrow={t("library.batchDelete.eyebrow")}
      title={t(
        total === 1
          ? "library.batchDelete.titleOne"
          : "library.batchDelete.titleOther",
        { count: formatNumber(total) },
      )}
      description={t("library.batchDelete.description")}
      onClose={onClose}
      dismissible={!pending}
      className="library-batch-delete"
    >
      <form className="library-form" onSubmit={handleSubmit}>
        <div className="library-batch-delete__summary">
          <span className="library-batch-delete__count">
            <Icon name="file" size={14} />
            {t(
              files.length === 1
                ? "library.batchDelete.filesCountOne"
                : "library.batchDelete.filesCountOther",
              { count: formatNumber(files.length) },
            )}
          </span>
          <span className="library-batch-delete__count">
            <Icon name="folder" size={14} />
            {t(
              folders.length === 1
                ? "library.batchDelete.foldersCountOne"
                : "library.batchDelete.foldersCountOther",
              { count: formatNumber(folders.length) },
            )}
          </span>
        </div>

        {hasFolders ? (
          <div className="library-batch-delete__folders">
            <span className="eyebrow">{t("library.batchDelete.foldersHeading")}</span>
            <ul className="library-batch-delete__folder-list">
              {folders.slice(0, FOLDER_PREVIEW_LIMIT).map((folder) => (
                <li key={folder.path}>
                  <Icon name="folder" size={12} />
                  <code title={folder.path}>{folder.name}</code>
                </li>
              ))}
              {folders.length > FOLDER_PREVIEW_LIMIT ? (
                <li className="library-batch-delete__more">
                  {t("library.batchDelete.more", {
                    count: formatNumber(folders.length - FOLDER_PREVIEW_LIMIT),
                  })}
                </li>
              ) : null}
            </ul>
          </div>
        ) : null}

        <div className="library-batch-delete__warning">
          <p className="library-folder-delete__warning-text">
            <Icon name="info" size={14} />
            {t("library.batchDelete.warningRoot")}
          </p>
        </div>

        {error ? (
          <p className="library-form__error" role="alert">
            <Icon name="info" size={15} />
            <span>
              <strong>{t("library.batchDelete.error")}</strong> {error}
            </span>
          </p>
        ) : null}

        <div className="library-form__actions">
          <Button
            variant="ghost"
            size="sm"
            onClick={onClose}
            disabled={pending}
            data-autofocus
          >
            {t("library.common.cancel")}
          </Button>
          <Button
            type="submit"
            variant="primary"
            size="sm"
            disabled={pending || !canSubmit}
          >
            {pending
              ? t("library.batchDelete.pending")
              : t("library.batchDelete.submit")}
            <Icon name="paperBasket" size={15} />
          </Button>
        </div>
      </form>
    </LibraryDialog>
  );
}
