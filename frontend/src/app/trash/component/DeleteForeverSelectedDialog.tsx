import { useState } from "react";
import { useQueryClient } from "@tanstack/react-query";

import { Button } from "../../component/Button";
import { ConfirmDialog } from "../../component/ConfirmDialog";
import { Icon } from "../../component/Icon";
import { useToast } from "../../component/Toast";
import { deleteTrashEntriesForever } from "../../generated-apis-types/trash/trash";
import type { TrashEntrySchema } from "../../generated-apis-types/schemas";
import { useApiErrorMessage, useI18n } from "../../i18n";
import { invalidateArchiveViews, invalidateTrash, TRASH_BATCH_SIZE } from "../hook/useTrashRestore";
import { chunk } from "../selection";

/** How many names the confirmation lists before "and N more". */
const LISTED_NAMES = 5;

/**
 * Erase several basket entries forever: every version of their files and the
 * stored originals. Requests go out in batches; when some fail the dialog
 * stays open on the ones left, so the person can try again or keep them.
 */
export function DeleteForeverSelectedDialog({
  entries,
  onClose,
}: {
  readonly entries: readonly TrashEntrySchema[];
  readonly onClose: () => void;
}) {
  const { t, formatBytes, formatNumber, tp } = useI18n();
  const errorMessage = useApiErrorMessage();
  const toast = useToast();
  const queryClient = useQueryClient();
  const [remaining, setRemaining] = useState<readonly TrashEntrySchema[]>(entries);
  const [pending, setPending] = useState(false);
  const [summary, setSummary] = useState<string | null>(null);

  const fileCount = remaining.reduce(
    (sum, entry) => sum + (entry.kind === "folder" ? entry.file_count : 1),
    0,
  );
  const bytes = remaining.reduce((sum, entry) => sum + entry.size_bytes, 0);
  const listed = remaining.slice(0, LISTED_NAMES);

  const submit = async () => {
    setPending(true);
    setSummary(null);
    const deleted = new Set<number>();
    let failure: unknown = null;
    for (const ids of chunk(
      remaining.map((entry) => entry.id),
      TRASH_BATCH_SIZE,
    )) {
      try {
        const response = await deleteTrashEntriesForever({ entry_ids: ids });
        for (const item of response.results) {
          // A missing entry is already gone, which is what was asked for.
          if (item.status === "deleted" || item.status === "missing") {
            deleted.add(item.id);
          }
        }
      } catch (error) {
        failure = error;
      }
    }
    invalidateTrash(queryClient);
    invalidateArchiveViews(queryClient);
    setPending(false);
    const left = remaining.filter((entry) => !deleted.has(entry.id));
    if (left.length === 0) {
      toast.success(t("trash.toast.deletedForeverMany", { count: formatNumber(deleted.size) }));
      onClose();
      return;
    }
    setRemaining(left);
    setSummary(
      failure !== null && deleted.size === 0
        ? errorMessage(failure, "library.errors.generic")
        : t("trash.foreverSelected.partial", {
            done: formatNumber(deleted.size),
            failed: formatNumber(left.length),
          }),
    );
  };

  return (
    <ConfirmDialog
      eyebrow={t("trash.forever.eyebrow")}
      title={t("trash.foreverSelected.title", { count: formatNumber(remaining.length) })}
      description={t("trash.foreverSelected.body", {
        files: tp("trash.row.files", fileCount),
        size: formatBytes(bytes),
      })}
      onClose={pending ? () => undefined : onClose}
      actions={
        <>
          <Button variant="ghost" size="sm" onClick={onClose} disabled={pending} data-autofocus>
            {t("trash.foreverSelected.keep")}
          </Button>
          <Button variant="danger" size="sm" onClick={() => void submit()} disabled={pending}>
            <Icon name="trash" size={14} />
            {pending ? t("trash.forever.pending") : t("trash.forever.submit")}
          </Button>
        </>
      }
    >
      <ul className="trash-props-names">
        {listed.map((entry) => (
          <li key={entry.id} title={entry.original_path}>
            {entry.name}
          </li>
        ))}
        {remaining.length > listed.length ? (
          <li className="trash-muted">
            {t("trash.foreverSelected.more", {
              count: formatNumber(remaining.length - listed.length),
            })}
          </li>
        ) : null}
      </ul>
      {summary ? (
        <p className="trash-dialog__error" role="alert">
          <Icon name="info" size={14} />
          {summary}
        </p>
      ) : null}
    </ConfirmDialog>
  );
}
