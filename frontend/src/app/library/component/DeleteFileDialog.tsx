import { useQueryClient } from "@tanstack/react-query";

import { useDeleteLibrarySelection } from "../../generated-apis-types/files/files";
import { Button } from "../../component/Button";
import { Icon } from "../../component/Icon";
import { useI18n } from "../../i18n";
import { useTrashUndo } from "../hook/useTrashUndo";
import { LibraryDialog } from "./LibraryDialog";
import { describeError, invalidateLibraryQueries } from "./library-utils";

interface DeleteFileDialogProps {
  readonly fileId: number;
  readonly fileName: string;
  readonly rawFilePath: string;
  readonly onClose: () => void;
  readonly onDeleted: () => void;
}

/**
 * Confirms moving one file to the paper basket. Nothing is erased, so the
 * dialog stays light; the toast afterwards offers Undo.
 */
export function DeleteFileDialog({
  fileId,
  fileName,
  rawFilePath,
  onClose,
  onDeleted,
}: DeleteFileDialogProps) {
  const { t } = useI18n();
  const queryClient = useQueryClient();
  const announce = useTrashUndo();

  // The batch route returns the basket entry id, which the Undo toast needs.
  const deleteMutation = useDeleteLibrarySelection({
    mutation: {
      onSuccess: (result) => {
        announce(result, t("library.delete.deletedToast", { name: fileName }), fileName);
        invalidateLibraryQueries(queryClient, {
          paths: true,
          stats: true,
          timeline: true,
          search: true,
          fileIds: [fileId],
        });
        onDeleted();
      },
    },
  });

  const pending = deleteMutation.isPending;
  const error = deleteMutation.error ? describeError(deleteMutation.error) : null;

  return (
    <LibraryDialog
      eyebrow={t("library.delete.eyebrow")}
      title={t("library.delete.title", { name: fileName })}
      description={t("library.delete.description")}
      onClose={onClose}
      dismissible={!pending}
      className="library-confirm"
    >
      <div className="library-confirm__path">
        <span className="eyebrow">{t("library.delete.path")}</span>
        <code>{rawFilePath}</code>
      </div>

      {error ? (
        <p className="library-form__error" role="alert">
          <Icon name="info" size={15} />
          <span>{error}</span>
        </p>
      ) : null}

      <div className="library-form__actions">
        <Button variant="ghost" size="sm" onClick={onClose} disabled={pending}>
          {t("library.delete.keep")}
        </Button>
        <Button
          variant="primary"
          size="sm"
          onClick={() => deleteMutation.mutate({ data: { file_ids: [fileId] } })}
          disabled={pending}
        >
          {pending ? t("library.delete.pending") : t("library.delete.submit")}
          <Icon name="paperBasket" size={15} />
        </Button>
      </div>
    </LibraryDialog>
  );
}
