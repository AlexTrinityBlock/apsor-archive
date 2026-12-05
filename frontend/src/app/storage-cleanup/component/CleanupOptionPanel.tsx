import { useId, useState } from "react";

import { Button } from "../../component/Button";
import { Icon } from "../../component/Icon";
import { Panel } from "../../component/Panel";
import { usePreviewStorageCleanup } from "../../generated-apis-types/storage-cleanup/storage-cleanup";
import type {
  StorageAccountUsageSchema,
  StorageCleanupPreviewSchema,
} from "../../generated-apis-types/schemas";
import { useApiErrorMessage, useI18n } from "../../i18n";
import { formatBytes } from "../../../lib/format";
import {
  EMPTY_FORM,
  MAX_KEEP_VERSIONS,
  MAX_OLDER_THAN_DAYS,
  affectedAccounts,
  previewRequest,
  type CleanupAction,
  type CleanupForm,
} from "../cleanup-rules";

/**
 * One cleanup action: its options, a preview of what it would remove per
 * account (counts only), and the button that opens the confirmation. Any
 * change to the options drops the preview, so a run always matches what the
 * reader last saw.
 */
export function CleanupOptionPanel({
  action,
  accounts,
  busy,
  onRun,
}: {
  readonly action: CleanupAction;
  readonly accounts: readonly StorageAccountUsageSchema[];
  /** A run is queued or running; previews still work, starting does not. */
  readonly busy: boolean;
  readonly onRun: (preview: StorageCleanupPreviewSchema, done: () => void) => void;
}) {
  const { t, formatNumber, formatDateTime } = useI18n();
  const apiErrorMessage = useApiErrorMessage();
  const accountId = useId();
  const daysId = useId();
  const keepId = useId();
  const hintId = useId();
  const [form, setForm] = useState<CleanupForm>(EMPTY_FORM);
  const [preview, setPreview] = useState<StorageCleanupPreviewSchema | null>(null);
  const mutation = usePreviewStorageCleanup();
  const request = previewRequest(action, form);
  const versions = action === "prune_versions";

  const update = (next: Partial<CleanupForm>) => {
    setForm((current) => ({ ...current, ...next }));
    setPreview(null);
    mutation.reset();
  };

  const runPreview = async () => {
    if (request === null) {
      return;
    }
    try {
      setPreview(await mutation.mutateAsync({ data: request }));
    } catch {
      setPreview(null);
    }
  };

  const affected = preview ? affectedAccounts(preview.accounts) : [];

  return (
    <Panel
      className="cleanup-panel"
      eyebrow={t("trash.admin.eyebrow")}
      title={t(`trash.admin.actions.${action}`)}
    >
      <p className="cleanup-panel__description">
        {t(versions ? "trash.admin.versions.description" : "trash.admin.basket.description")}
      </p>
      <div className="cleanup-panel__fields">
        <label className="cleanup-field" htmlFor={accountId}>
          <span>{t("trash.admin.form.account")}</span>
          <select
            id={accountId}
            className="input"
            value={form.userId === null ? "" : String(form.userId)}
            onChange={(event) =>
              update({ userId: event.target.value ? Number(event.target.value) : null })
            }
          >
            <option value="">{t("trash.admin.form.allAccounts")}</option>
            {accounts.map((account) => (
              <option key={account.user_id} value={account.user_id}>
                {account.display_name} (@{account.username})
              </option>
            ))}
          </select>
        </label>
        <label className="cleanup-field" htmlFor={daysId}>
          <span>
            {t(versions ? "trash.admin.versions.ageLabel" : "trash.admin.basket.ageLabel")}
          </span>
          <input
            id={daysId}
            className="input"
            type="number"
            inputMode="numeric"
            min={0}
            max={MAX_OLDER_THAN_DAYS}
            step={1}
            value={form.olderThanDays}
            aria-describedby={hintId}
            onChange={(event) => update({ olderThanDays: event.target.value })}
          />
        </label>
        {versions ? (
          <label className="cleanup-field" htmlFor={keepId}>
            <span>{t("trash.admin.versions.keepLabel")}</span>
            <input
              id={keepId}
              className="input"
              type="number"
              inputMode="numeric"
              min={0}
              max={MAX_KEEP_VERSIONS}
              step={1}
              value={form.keepVersions}
              onChange={(event) => update({ keepVersions: event.target.value })}
            />
          </label>
        ) : null}
        <p className="cleanup-field__hint" id={hintId}>
          {t("trash.admin.form.ageHint")}
        </p>
      </div>

      <div className="cleanup-panel__actions">
        <Button
          variant="secondary"
          size="sm"
          onClick={() => void runPreview()}
          disabled={request === null || mutation.isPending}
        >
          <Icon name="search" size={14} />
          {mutation.isPending ? t("trash.admin.form.previewing") : t("trash.admin.form.preview")}
        </Button>
      </div>

      {mutation.isError ? (
        <p className="cleanup-panel__error" role="alert">
          <Icon name="info" size={14} />
          {apiErrorMessage(mutation.error, "trash.admin.errors.invalid")}
        </p>
      ) : null}

      {preview ? (
        <div className="cleanup-preview" aria-live="polite">
          {preview.items === 0 ? (
            <p className="cleanup-preview__summary">{t("trash.admin.form.nothing")}</p>
          ) : (
            <>
              <p className="cleanup-preview__summary">
                {t("trash.admin.form.previewResult", {
                  items: formatNumber(preview.items),
                  files: formatNumber(preview.files),
                  size: formatBytes(preview.bytes),
                  accounts: formatNumber(affected.length),
                })}
              </p>
              <ul className="cleanup-preview__list" aria-label={t("trash.admin.form.previewList")}>
                {affected.map((row) => (
                  <li key={row.user_id}>
                    <span>@{row.username}</span>
                    <span className="cleanup-preview__count">
                      {t("trash.admin.form.accountRow", {
                        items: formatNumber(row.items),
                        size: formatBytes(row.bytes),
                      })}
                    </span>
                  </li>
                ))}
              </ul>
            </>
          )}
          <p className="cleanup-preview__time">
            {t("trash.admin.form.previewTakenAt", { time: formatDateTime(preview.as_of) })}
          </p>
          {preview.items > 0 ? (
            <div className="cleanup-panel__actions">
              <Button
                variant="danger"
                size="sm"
                disabled={busy}
                onClick={() =>
                  onRun(preview, () => {
                    setPreview(null);
                    mutation.reset();
                  })
                }
              >
                <Icon name="trash" size={14} />
                {t("trash.admin.form.run")}
              </Button>
              {busy ? <p className="cleanup-panel__note">{t("trash.admin.form.activeRun")}</p> : null}
            </div>
          ) : null}
        </div>
      ) : null}
    </Panel>
  );
}
