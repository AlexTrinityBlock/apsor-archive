import { useId, useRef, useState, type FormEvent } from "react";

import { Button } from "../../component/Button";
import { ConfirmDialog } from "../../component/ConfirmDialog";
import { Icon } from "../../component/Icon";
import { useStartStorageCleanup } from "../../generated-apis-types/storage-cleanup/storage-cleanup";
import type {
  StorageCleanupPreviewSchema,
  StorageCleanupRunSchema,
} from "../../generated-apis-types/schemas";
import { useApiErrorMessage, useI18n } from "../../i18n";
import { formatBytes } from "../../../lib/format";
import { affectedAccounts, runRequest } from "../cleanup-rules";

/**
 * The last step before a cleanup: the previewed numbers, an explicit
 * acknowledgement, and the root password again. The password lives only in
 * this dialog's state and is cleared after any failure.
 */
export function CleanupConfirmDialog({
  preview,
  targetLabel,
  optionsLabel,
  onClose,
  onStarted,
}: {
  readonly preview: StorageCleanupPreviewSchema;
  readonly targetLabel: string;
  readonly optionsLabel: string;
  readonly onClose: () => void;
  readonly onStarted: (run: StorageCleanupRunSchema) => void;
}) {
  const { t, formatNumber } = useI18n();
  const apiErrorMessage = useApiErrorMessage();
  const formId = useId();
  const passwordId = useId();
  const hintId = useId();
  const passwordRef = useRef<HTMLInputElement>(null);
  const [password, setPassword] = useState("");
  const [showPassword, setShowPassword] = useState(false);
  const [acknowledged, setAcknowledged] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const start = useStartStorageCleanup();
  const pending = start.isPending;

  const submit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (pending || !acknowledged) {
      return;
    }
    if (password.length === 0) {
      setError(t("trash.admin.confirm.passwordRequired"));
      passwordRef.current?.focus();
      return;
    }
    setError(null);
    try {
      const run = await start.mutateAsync({ data: runRequest(preview, password) });
      setPassword("");
      onStarted(run);
    } catch (caught) {
      setPassword("");
      setShowPassword(false);
      setError(apiErrorMessage(caught, "trash.admin.errors.invalid"));
      passwordRef.current?.focus();
    }
  };

  const title =
    preview.action === "empty_basket"
      ? t("trash.admin.confirm.titleBasket")
      : t("trash.admin.confirm.titleVersions");

  return (
    <ConfirmDialog
      eyebrow={t("trash.admin.confirm.eyebrow")}
      title={title}
      onClose={pending ? () => undefined : onClose}
      actions={
        <>
          <Button variant="ghost" size="sm" onClick={onClose} disabled={pending}>
            {t("trash.admin.confirm.cancel")}
          </Button>
          <Button
            type="submit"
            form={formId}
            variant="danger"
            size="sm"
            disabled={pending || !acknowledged || password.length === 0}
          >
            <Icon name="trash" size={14} />
            {pending ? t("trash.admin.confirm.pending") : t("trash.admin.confirm.submit")}
          </Button>
        </>
      }
    >
      <form id={formId} className="cleanup-confirm" onSubmit={(event) => void submit(event)}>
        <p className="cleanup-confirm__numbers">
          {t("trash.admin.confirm.summary", {
            items: formatNumber(preview.items),
            files: formatNumber(preview.files),
            size: formatBytes(preview.bytes),
            accounts: formatNumber(affectedAccounts(preview.accounts).length),
          })}
        </p>
        <p className="cleanup-confirm__meta">
          {t("trash.admin.confirm.target", { target: targetLabel })} · {optionsLabel}
        </p>
        <label className="cleanup-confirm__ack">
          <input
            type="checkbox"
            checked={acknowledged}
            disabled={pending}
            onChange={(event) => setAcknowledged(event.target.checked)}
          />
          <span>{t("trash.admin.confirm.ack")}</span>
        </label>
        <label className="cleanup-field" htmlFor={passwordId}>
          <span>{t("trash.admin.confirm.password")}</span>
          <span className="cleanup-confirm__password">
            <input
              ref={passwordRef}
              id={passwordId}
              className="input"
              type={showPassword ? "text" : "password"}
              autoComplete="current-password"
              value={password}
              disabled={pending}
              aria-describedby={hintId}
              aria-invalid={error !== null}
              data-autofocus
              onChange={(event) => setPassword(event.target.value)}
            />
            <button
              type="button"
              className="cleanup-confirm__toggle"
              onClick={() => setShowPassword((value) => !value)}
              aria-pressed={showPassword}
              disabled={pending}
            >
              {showPassword
                ? t("trash.admin.confirm.hidePassword")
                : t("trash.admin.confirm.showPassword")}
            </button>
          </span>
        </label>
        <p className="cleanup-field__hint" id={hintId}>
          {t("trash.admin.confirm.passwordHint")}
        </p>
        {error ? (
          <p className="cleanup-panel__error" role="alert">
            <Icon name="info" size={14} />
            {error}
          </p>
        ) : null}
      </form>
    </ConfirmDialog>
  );
}
