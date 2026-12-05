import { useCallback, useEffect, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";

import { Button } from "../../component/Button";
import { ConfirmDialog } from "../../component/ConfirmDialog";
import { Icon } from "../../component/Icon";
import { useToast } from "../../component/Toast";
import { emptyTrash, getTrashTotals } from "../../generated-apis-types/trash/trash";
import type { TrashTotalsSchema } from "../../generated-apis-types/schemas";
import { useApiErrorMessage, useI18n } from "../../i18n";
import { formatBytes } from "../../../lib/format";
import { ApiError } from "../../../apis/fetch-client";
import { invalidateArchiveViews, invalidateTrash } from "../hook/useTrashRestore";

/**
 * Empty the whole paper basket forever. The numbers are fetched fresh when the
 * dialog opens, and the request carries that snapshot (the newest deletion time
 * and the entry count), so anything set aside while the dialog is open is kept.
 * When the server finds more entries than the person confirmed, nothing is
 * erased: the dialog reloads the numbers and asks again.
 */
export function EmptyBasketDialog({
  onClose,
  onEmptied,
}: {
  readonly onClose: () => void;
  readonly onEmptied: () => void;
}) {
  const { t, formatNumber } = useI18n();
  const errorMessage = useApiErrorMessage();
  const toast = useToast();
  const queryClient = useQueryClient();
  const [totals, setTotals] = useState<TrashTotalsSchema | null>(null);
  const [loadError, setLoadError] = useState<unknown>(null);
  const [acknowledged, setAcknowledged] = useState(false);
  const [pending, setPending] = useState(false);
  const [submitError, setSubmitError] = useState<unknown>(null);

  const reloadTotals = useCallback(() => {
    void getTrashTotals()
      .then(setTotals)
      .catch((error: unknown) => setLoadError(error));
  }, []);

  useEffect(() => {
    let active = true;
    getTrashTotals()
      .then((value) => {
        if (active) {
          setTotals(value);
        }
      })
      .catch((error: unknown) => {
        if (active) {
          setLoadError(error);
        }
      });
    return () => {
      active = false;
    };
  }, []);

  const submit = async () => {
    if (!totals || pending) {
      return;
    }
    setPending(true);
    setSubmitError(null);
    try {
      if (!totals.newest_deleted_at) {
        onEmptied();
        return;
      }
      const result = await emptyTrash({
        deleted_through: totals.newest_deleted_at,
        expected_entries: totals.entries,
      });
      toast.success(t("trash.toast.emptied", { count: formatNumber(result.deleted_entries) }));
      if (result.remaining_entries > 0) {
        toast.info(
          t("trash.toast.arrivedDuringEmpty", { count: formatNumber(result.remaining_entries) }),
        );
      }
      invalidateTrash(queryClient);
      invalidateArchiveViews(queryClient);
      onEmptied();
    } catch (error) {
      setSubmitError(error);
      setPending(false);
      if (error instanceof ApiError && error.code === "trash_changed") {
        setAcknowledged(false);
        setTotals(null);
        reloadTotals();
      }
    }
  };

  const count = totals ? formatNumber(totals.entries) : "";
  let files = "";
  if (totals) {
    const key = totals.files === 1 ? "trash.row.filesOne" : "trash.row.filesOther";
    files = t(key, { count: formatNumber(totals.files) });
  }

  return (
    <ConfirmDialog
      eyebrow={t("trash.emptyAll.eyebrow")}
      title={t("trash.emptyAll.title")}
      onClose={pending ? () => undefined : onClose}
      actions={
        <>
          <Button variant="ghost" size="sm" onClick={onClose} disabled={pending} data-autofocus>
            {t("trash.emptyAll.keep")}
          </Button>
          <Button
            variant="danger"
            size="sm"
            onClick={() => void submit()}
            disabled={pending || !acknowledged || !totals || totals.entries === 0}
          >
            <Icon name="trash" size={14} />
            {pending ? t("trash.emptyAll.pending") : t("trash.emptyAll.submit")}
          </Button>
        </>
      }
    >
      {totals ? (
        <div className="trash-dialog__summary">
          <p className="trash-dialog__numbers">
            {t("trash.emptyAll.summary", {
              count,
              files,
              size: formatBytes(totals.size_bytes),
            })}
          </p>
          {totals.by_agent > 0 ? (
            <p>{t("trash.emptyAll.byLibrarian", { count: formatNumber(totals.by_agent) })}</p>
          ) : null}
          <p>{t("trash.emptyAll.advice")}</p>
          <label className="trash-dialog__ack">
            <input
              type="checkbox"
              checked={acknowledged}
              disabled={pending}
              onChange={(event) => setAcknowledged(event.target.checked)}
            />
            <span>{t("trash.emptyAll.ack", { count })}</span>
          </label>
        </div>
      ) : (
        <p className="trash-dialog__loading" role="status">
          {loadError
            ? errorMessage(loadError, "library.errors.generic")
            : t("trash.emptyAll.loading")}
        </p>
      )}
      {submitError ? (
        <p className="trash-dialog__error" role="alert">
          <Icon name="info" size={14} />
          {errorMessage(submitError, "library.errors.generic")}
        </p>
      ) : null}
    </ConfirmDialog>
  );
}
