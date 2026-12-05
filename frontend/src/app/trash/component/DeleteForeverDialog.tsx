import { useQueryClient } from "@tanstack/react-query";

import { Button } from "../../component/Button";
import { ConfirmDialog } from "../../component/ConfirmDialog";
import { Icon } from "../../component/Icon";
import { useToast } from "../../component/Toast";
import { useDeleteTrashEntryForever } from "../../generated-apis-types/trash/trash";
import type { TrashEntrySchema } from "../../generated-apis-types/schemas";
import { useApiErrorMessage, useI18n } from "../../i18n";
import { formatBytes } from "../../../lib/format";
import { invalidateArchiveViews, invalidateTrash } from "../hook/useTrashRestore";

/**
 * The one stark step in the paper basket: erase one entry, every version of
 * its files, and the stored originals. Reached only through the row menu, with
 * "Keep it" focused first, and never offered to the librarian.
 */
export function DeleteForeverDialog({
  entry,
  onClose,
  onDeleted,
}: {
  readonly entry: TrashEntrySchema;
  readonly onClose: () => void;
  readonly onDeleted: () => void;
}) {
  const { t, formatNumber } = useI18n();
  const errorMessage = useApiErrorMessage();
  const toast = useToast();
  const queryClient = useQueryClient();
  const mutation = useDeleteTrashEntryForever({
    mutation: {
      onSuccess: () => {
        toast.success(t("trash.toast.deletedForever", { name: entry.name }));
        invalidateTrash(queryClient);
        invalidateArchiveViews(queryClient);
        onDeleted();
      },
    },
  });
  const pending = mutation.isPending;
  const size = formatBytes(entry.size_bytes);
  const files = t(entry.file_count === 1 ? "trash.row.filesOne" : "trash.row.filesOther", {
    count: formatNumber(entry.file_count),
  });

  return (
    <ConfirmDialog
      eyebrow={t("trash.forever.eyebrow")}
      title={t("trash.forever.title", { name: entry.name })}
      description={
        entry.kind === "folder"
          ? t("trash.forever.bodyFolder", { files, size })
          : t("trash.forever.bodyFile", { size })
      }
      onClose={pending ? () => undefined : onClose}
      actions={
        <>
          <Button variant="ghost" size="sm" onClick={onClose} disabled={pending} data-autofocus>
            {t("trash.forever.keep")}
          </Button>
          <Button
            variant="danger"
            size="sm"
            onClick={() => mutation.mutate({ entryId: entry.id })}
            disabled={pending}
          >
            <Icon name="trash" size={14} />
            {pending ? t("trash.forever.pending") : t("trash.forever.submit")}
          </Button>
        </>
      }
    >
      <code className="trash-dialog__path">{entry.original_path}</code>
      {mutation.error ? (
        <p className="trash-dialog__error" role="alert">
          <Icon name="info" size={14} />
          {errorMessage(mutation.error, "library.errors.generic")}
        </p>
      ) : null}
    </ConfirmDialog>
  );
}
