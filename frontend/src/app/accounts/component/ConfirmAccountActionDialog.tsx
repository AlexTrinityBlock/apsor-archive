import { useId, useState } from "react";

import { Button } from "../../component/Button";
import { Icon } from "../../component/Icon";
import type { AccountSchema } from "../../generated-apis-types/schemas";
import { useI18n } from "../../i18n";
import { AccountDialog } from "./AccountDialog";
import "../accounts.css";

export type AccountAction =
  "disable" | "enable" | "reset" | "impersonate" | "delete";

/** What root types to delete an account: its username and root's password. */
export interface AccountDeleteConfirmation {
  readonly username: string;
  readonly password: string;
}

interface ConfirmAccountActionDialogProps {
  readonly action: AccountAction;
  readonly account: AccountSchema;
  readonly onClose: () => void;
  readonly onConfirm: (confirmation?: AccountDeleteConfirmation) => void;
  readonly submitting: boolean;
  readonly error: string | null;
}

/** Confirmation for a disruptive account action, with the impact spelled out. */
export function ConfirmAccountActionDialog({
  action,
  account,
  onClose,
  onConfirm,
  submitting,
  error,
}: ConfirmAccountActionDialogProps) {
  const { t } = useI18n();
  const fieldId = useId();
  const [typedUsername, setTypedUsername] = useState("");
  const [password, setPassword] = useState("");
  const deleting = action === "delete";
  const deleteReady =
    typedUsername.trim() === account.username && password.length > 0;

  let title = t("core.accounts.disable");
  let description = t("core.accounts.disableConfirm");
  let confirmLabel = t("core.accounts.disable");
  let confirmVariant: "primary" | "danger" = "danger";
  if (action === "enable") {
    title = t("core.accounts.enable");
    description = t("core.accounts.enableConfirm");
    confirmLabel = t("core.accounts.enable");
    confirmVariant = "primary";
  } else if (action === "reset") {
    title = t("core.accounts.resetTitle");
    description = t("core.accounts.resetDescription");
    confirmLabel = t("core.accounts.resetPassword");
  } else if (action === "impersonate") {
    title = t("core.accounts.impersonateTitle");
    description = t("core.accounts.impersonateDescription");
    confirmLabel = t("core.accounts.impersonate");
    confirmVariant = "primary";
  } else if (deleting) {
    title = t("core.accounts.deleteTitle");
    description = t("core.accounts.deleteDescription");
    confirmLabel = t("core.accounts.deleteConfirmButton");
  }

  const confirm = () => {
    if (!deleting) {
      onConfirm();
    } else if (deleteReady) {
      onConfirm({ username: typedUsername.trim(), password });
    }
  };

  return (
    <AccountDialog
      eyebrow={t("core.accounts.eyebrow")}
      title={title}
      description={description}
      onClose={onClose}
      busy={submitting}
      actions={
        <>
          <Button
            type="button"
            variant="ghost"
            onClick={onClose}
            disabled={submitting}
            data-autofocus
          >
            {t("core.accounts.cancel")}
          </Button>
          <Button
            type="button"
            variant={confirmVariant}
            onClick={confirm}
            disabled={submitting || (deleting && !deleteReady)}
          >
            {submitting ? t("core.accounts.working") : confirmLabel}
          </Button>
        </>
      }
    >
      <div className="accounts-confirm">
        <p className="accounts-confirm__identity">
          <strong>{account.display_name ?? account.username}</strong>
          <span>@{account.username}</span>
        </p>
        {action === "impersonate" ? (
          <p className="accounts-confirm__warning">
            <Icon name="info" size={15} />
            {t("core.accounts.impersonateWarning")}
          </p>
        ) : null}
        {deleting ? (
          <form
            className="accounts-form"
            noValidate
            onSubmit={(event) => {
              event.preventDefault();
              confirm();
            }}
          >
            <p className="accounts-confirm__warning">
              <Icon name="info" size={15} />
              {t("core.accounts.deleteWarning")}
            </p>
            <div className="field">
              <label className="field-label" htmlFor={`${fieldId}-username`}>
                {t("core.accounts.deleteTypeUsername", {
                  username: account.username,
                })}
              </label>
              <input
                className="input"
                id={`${fieldId}-username`}
                value={typedUsername}
                onChange={(event) => setTypedUsername(event.target.value)}
                autoComplete="off"
                autoCapitalize="none"
                spellCheck={false}
                disabled={submitting}
              />
            </div>
            <div className="field">
              <label className="field-label" htmlFor={`${fieldId}-password`}>
                {t("core.accounts.deleteRootPassword")}
              </label>
              <input
                className="input"
                id={`${fieldId}-password`}
                type="password"
                value={password}
                onChange={(event) => setPassword(event.target.value)}
                autoComplete="current-password"
                disabled={submitting}
              />
            </div>
            <button type="submit" hidden />
          </form>
        ) : null}
        {error ? (
          <p className="accounts-form__error" role="alert">
            <Icon name="info" size={15} />
            {error}
          </p>
        ) : null}
      </div>
    </AccountDialog>
  );
}
