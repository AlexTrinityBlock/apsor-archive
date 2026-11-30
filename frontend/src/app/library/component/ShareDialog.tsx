import { useMemo, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";

import type {
  DirectoryAccountSchema,
  ListItemSharesParams,
} from "../../generated-apis-types/schemas";
import {
  createShare,
  deleteShare,
  getListItemSharesQueryKey,
  useListItemShares,
} from "../../generated-apis-types/shares/shares";
import { Button } from "../../component/Button";
import { Icon } from "../../component/Icon";
import { QueryState } from "../../component/QueryState";
import { useToast } from "../../component/Toast";
import { useI18n } from "../../i18n";
import { LibraryDialog } from "./LibraryDialog";
import { describeError } from "./library-utils";
import { UserSearchSelect } from "./UserSearchSelect";
import { accountLabel } from "./user-search";

export type ShareTarget =
  | { readonly kind: "file"; readonly fileId: number; readonly name: string }
  | { readonly kind: "folder"; readonly path: string; readonly name: string };

interface ShareDialogProps {
  readonly target: ShareTarget;
  readonly onClose: () => void;
}

function shareParams(target: ShareTarget): ListItemSharesParams {
  return target.kind === "file"
    ? { file_id: target.fileId }
    : { folder_path: target.path };
}

/**
 * Share one file or folder read-only with other accounts. Recipients are
 * picked with the async account search; the current list shows who has
 * access and revokes a share immediately.
 */
export function ShareDialog({ target, onClose }: ShareDialogProps) {
  const { t } = useI18n();
  const toast = useToast();
  const queryClient = useQueryClient();
  const params = useMemo(() => shareParams(target), [target]);
  const shares = useListItemShares(params);
  const [pendingId, setPendingId] = useState<number | null>(null);
  const [error, setError] = useState<string | null>(null);

  const recipients = useMemo(() => shares.data?.shares ?? [], [shares.data]);
  const excluded = useMemo(
    () => new Set(recipients.map((share) => share.recipient.user_id)),
    [recipients],
  );

  const refresh = () =>
    queryClient.invalidateQueries({ queryKey: getListItemSharesQueryKey(params) });

  const add = async (account: DirectoryAccountSchema) => {
    setError(null);
    setPendingId(account.user_id);
    try {
      await createShare({
        ...(target.kind === "file"
          ? { file_id: target.fileId }
          : { folder_path: target.path }),
        recipient_user_id: account.user_id,
      });
      toast.success(
        t("library.share.addedToast", {
          name: target.name,
          account: accountLabel(account),
        }),
      );
      await refresh();
    } catch (caught) {
      setError(describeError(caught));
    } finally {
      setPendingId(null);
    }
  };

  const remove = async (shareId: number, label: string) => {
    setError(null);
    setPendingId(shareId);
    try {
      await deleteShare(shareId);
      toast.success(t("library.share.removedToast", { account: label }));
      await refresh();
      void queryClient.invalidateQueries({ queryKey: ["/api/v1/shared-with-me"] });
    } catch (caught) {
      setError(describeError(caught));
    } finally {
      setPendingId(null);
    }
  };

  return (
    <LibraryDialog
      eyebrow={t("library.share.eyebrow")}
      title={t("library.share.title", { name: target.name })}
      description={t("library.share.description")}
      onClose={onClose}
      className="library-share-dialog"
    >
      <UserSearchSelect
        label={t("library.share.addLabel")}
        excludedUserIds={excluded}
        disabled={pendingId !== null}
        onSelect={(account) => void add(account)}
      />

      {error ? (
        <p className="library-form__error" role="alert">
          <Icon name="info" size={15} />
          <span>{error}</span>
        </p>
      ) : null}

      <section className="library-share-dialog__recipients" aria-live="polite">
        <h3 className="eyebrow">{t("library.share.currentTitle")}</h3>
        <QueryState
          loading={shares.isLoading}
          error={shares.error}
          loadingLabel={t("library.share.loadingRecipients")}
        >
          {recipients.length === 0 ? (
            <p className="library-share-dialog__empty">{t("library.share.noRecipients")}</p>
          ) : (
            <ul className="library-share-dialog__list">
              {recipients.map((share) => {
                const label = accountLabel(share.recipient);
                return (
                  <li key={share.id} className="library-share-dialog__row">
                    <span className="library-share-dialog__name">{label}</span>
                    <span className="library-share-dialog__permission">
                      {t("library.share.readOnly")}
                    </span>
                    <Button
                      variant="ghost"
                      size="sm"
                      disabled={pendingId !== null}
                      aria-label={t("library.share.removeAria", { account: label })}
                      onClick={() => void remove(share.id, label)}
                    >
                      <Icon name="close" size={14} />
                      {t("library.share.remove")}
                    </Button>
                  </li>
                );
              })}
            </ul>
          )}
        </QueryState>
      </section>

      <p className="library-share-dialog__note">{t("library.share.note")}</p>

      <div className="library-form__actions">
        <Button variant="primary" size="sm" onClick={onClose}>
          {t("library.share.done")}
        </Button>
      </div>
    </LibraryDialog>
  );
}
