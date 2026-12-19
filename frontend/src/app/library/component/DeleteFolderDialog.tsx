import { useQueryClient } from "@tanstack/react-query";

import type {
  DirectorySchema,
  LibraryDeleteResultSchema,
} from "../../generated-apis-types/schemas";
import { useDeleteLibrarySelection } from "../../generated-apis-types/files/files";
import { Button } from "../../component/Button";
import { Icon } from "../../component/Icon";
import { folderDisplayName } from "../../component/system-folder";
import { useI18n } from "../../i18n";
import { useTrashUndo } from "../hook/useTrashUndo";
import { LibraryDialog } from "./LibraryDialog";
import { describeError, invalidateLibraryQueries } from "./library-utils";

interface DeleteFolderDialogProps {
  readonly folder: DirectorySchema;
  readonly onClose: () => void;
  readonly onDeleted: (result: LibraryDeleteResultSchema) => void;
}

/**
 * Confirms moving one folder subtree to the paper basket as a single item.
 * The whole folder, or single files from it, can be restored later.
 */
export function DeleteFolderDialog({
  folder,
  onClose,
  onDeleted,
}: DeleteFolderDialogProps) {
  const { t } = useI18n();
  const queryClient = useQueryClient();
  const announce = useTrashUndo();

  const deleteMutation = useDeleteLibrarySelection({
    mutation: {
      onSuccess: (result) => {
        announce(
          result,
          t("library.folderDelete.deletedToast", { name: folder.name }),
          folder.name,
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

  return (
    <LibraryDialog
      eyebrow={t("library.folderDelete.eyebrow")}
      title={t("library.folderDelete.title", { name: folderDisplayName(folder, t) })}
      description={t("library.folderDelete.description")}
      onClose={onClose}
      dismissible={!pending}
      className="library-confirm library-folder-delete"
    >
      <div className="library-confirm__path">
        <span className="eyebrow">{t("library.folderDelete.path")}</span>
        <code>{folder.path}</code>
      </div>

      {error ? (
        <p className="library-form__error" role="alert">
          <Icon name="info" size={15} />
          <span>{error}</span>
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
          variant="primary"
          size="sm"
          onClick={() => deleteMutation.mutate({ data: { folder_paths: [folder.path] } })}
          disabled={pending}
        >
          {pending
            ? t("library.folderDelete.pending")
            : t("library.folderDelete.submit")}
          <Icon name="paperBasket" size={15} />
        </Button>
      </div>
    </LibraryDialog>
  );
}
