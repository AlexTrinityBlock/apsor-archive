import { useId, useState, type FormEvent } from "react";
import { useQueryClient } from "@tanstack/react-query";

import { useAuth } from "../../auth/AuthProvider";
import { Badge } from "../../component/Badge";
import { Button } from "../../component/Button";
import { ConfirmDialog } from "../../component/ConfirmDialog";
import { Icon } from "../../component/Icon";
import { Panel } from "../../component/Panel";
import { useToast } from "../../component/Toast";
import {
  getGetFileIndexSettingsQueryKey,
  getGetFileIndexStatusQueryKey,
  getListFileIndexAccountStatusQueryKey,
  useCancelFileIndexRebuild,
  useEstimateFileIndexRebuild,
  useGetFileIndexSettings,
  useGetFileIndexStatus,
  useListFileIndexAccountStatus,
  useResetFileIndexSettings,
  useResumeFileIndexRebuild,
  useStartFileIndexRebuild,
  useStartFileIndexRebuildAll,
  useUpdateFileIndexSettings,
} from "../../generated-apis-types";
import type {
  FileIndexRebuildJobSchema,
  FileIndexSettingsReadSchema,
  FileIndexStatusSchema,
} from "../../generated-apis-types/schemas";
import { useI18n, type TranslationKey } from "../../i18n";
import {
  draftEquals,
  draftFromPreset,
  draftFromValues,
  fieldRanges,
  invalidFields,
  isActiveJob,
  matchingPreset,
  progressPercent,
  shouldPoll,
  valuesFromDraft,
  type FileIndexDraft,
  type FileIndexField,
  type FileIndexPresetId,
} from "./file-index-utils";
import { apiErrorMessage } from "./settings-utils";

const POLL_MS = 2_000;

const PRESET_TEXT: Readonly<
  Record<FileIndexPresetId, { label: TranslationKey; hint: TranslationKey }>
> = {
  precise: {
    label: "settings.fileIndex.presetPreciseLabel",
    hint: "settings.fileIndex.presetPreciseHint",
  },
  balanced: {
    label: "settings.fileIndex.presetBalancedLabel",
    hint: "settings.fileIndex.presetBalancedHint",
  },
  legacy: {
    label: "settings.fileIndex.presetLegacyLabel",
    hint: "settings.fileIndex.presetLegacyHint",
  },
  custom: {
    label: "settings.fileIndex.presetCustomLabel",
    hint: "settings.fileIndex.presetCustomHint",
  },
};

const PAUSE_REASONS: Readonly<Record<string, TranslationKey>> = {
  chat_allowance: "settings.fileIndex.pausedChatAllowance",
  embedding_allowance: "settings.fileIndex.pausedEmbeddingAllowance",
};

function useInvalidateFileIndex(): () => Promise<void> {
  const queryClient = useQueryClient();
  return async () => {
    await Promise.all([
      queryClient.invalidateQueries({ queryKey: getGetFileIndexStatusQueryKey() }),
      queryClient.invalidateQueries({ queryKey: getGetFileIndexSettingsQueryKey() }),
      queryClient.invalidateQueries({ queryKey: getListFileIndexAccountStatusQueryKey() }),
    ]);
  };
}

/** The Search index tab: this archive's status, the profile, and (root) all accounts. */
export function SearchIndexSection() {
  const { isRoot } = useAuth();
  return (
    <div className="search-index">
      <FileIndexStatusPanel />
      <FileIndexPresetPanel canEdit={isRoot} />
      {isRoot ? <FileIndexAccountsPanel /> : null}
    </div>
  );
}

function PanelTitle({ titleKey }: { readonly titleKey: TranslationKey }) {
  const { t } = useI18n();
  return (
    <span className="settings-panel__title">
      <Icon name="layers" size={16} />
      {t(titleKey)}
    </span>
  );
}

function FileIndexStatusPanel() {
  const { t } = useI18n();
  const toast = useToast();
  const invalidate = useInvalidateFileIndex();
  const [confirming, setConfirming] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const statusQuery = useGetFileIndexStatus({
    query: {
      refetchInterval: (query) =>
        shouldPoll(query.state.data?.active_job) ? POLL_MS : false,
    },
  });
  const status = statusQuery.data;

  const onError = (failure: unknown) => setError(apiErrorMessage(failure));
  const start = useStartFileIndexRebuild({
    mutation: {
      onSuccess: async () => {
        setError(null);
        setConfirming(false);
        toast.success(t("settings.fileIndex.startedToast"));
        await invalidate();
      },
      onError: async (failure) => {
        setError(apiErrorMessage(failure));
        // A conflict means the status shown is stale (a job already exists).
        await invalidate();
      },
    },
  });
  const cancel = useCancelFileIndexRebuild({
    mutation: { onSuccess: invalidate, onError },
  });
  const resume = useResumeFileIndexRebuild({
    mutation: { onSuccess: invalidate, onError },
  });

  if (statusQuery.isPending) {
    return (
      <Panel
        title={<PanelTitle titleKey="settings.fileIndex.statusTitle" />}
        className="settings-panel"
      >
        <div
          className="runtime-loading"
          role="status"
          aria-busy="true"
          aria-label={t("settings.fileIndex.loadReadingAria")}
        >
          <span className="settings-skeleton settings-skeleton--line" />
          <span className="settings-skeleton settings-skeleton--line is-short" />
        </div>
      </Panel>
    );
  }
  if (!status) {
    return (
      <Panel
        title={<PanelTitle titleKey="settings.fileIndex.statusTitle" />}
        className="settings-panel"
      >
        <div className="settings-inline-error" role="alert">
          <Icon name="info" size={16} />
          <div>
            <strong>{t("settings.fileIndex.loadErrorTitle")}</strong>
            <p>{apiErrorMessage(statusQuery.error)}</p>
            <Button
              type="button"
              variant="ghost"
              size="sm"
              onClick={() => void statusQuery.refetch()}
              disabled={statusQuery.isFetching}
            >
              <Icon name="ring" size={14} />
              {t("core.common.retry")}
            </Button>
          </div>
        </div>
      </Panel>
    );
  }

  const job = status.active_job;
  const busy = start.isPending || cancel.isPending || resume.isPending;

  return (
    <Panel
      title={<PanelTitle titleKey="settings.fileIndex.statusTitle" />}
      className="settings-panel"
    >
      <p className="settings-lede">{t("settings.fileIndex.lede")}</p>
      {isActiveJob(job) && job ? (
        <RebuildProgress
          job={job}
          busy={busy}
          onCancel={() => cancel.mutate({ jobId: job.id })}
          onResume={() => resume.mutate({ jobId: job.id })}
        />
      ) : (
        <IdleStatus
          status={status}
          busy={busy}
          onRebuild={() => {
            setError(null);
            setConfirming(true);
          }}
        />
      )}
      {!isActiveJob(job) && status.last_job ? <LastJob job={status.last_job} /> : null}
      {error && !confirming ? (
        <p className="settings-inline-error" role="alert">
          <Icon name="info" size={15} />
          <span>{error}</span>
        </p>
      ) : null}
      {confirming ? (
        <RebuildConfirmDialog
          starting={start.isPending}
          error={error}
          onClose={() => {
            setConfirming(false);
            setError(null);
          }}
          onConfirm={() => {
            if (!start.isPending) {
              setError(null);
              start.mutate({ data: { scope: "outdated" } });
            }
          }}
        />
      ) : null}
    </Panel>
  );
}

function IdleStatus({
  status,
  busy,
  onRebuild,
}: {
  readonly status: FileIndexStatusSchema;
  readonly busy: boolean;
  readonly onRebuild: () => void;
}) {
  const { t, formatNumber } = useI18n();
  if (status.files_total === 0) {
    return <p className="search-index__note">{t("settings.fileIndex.noFiles")}</p>;
  }
  if (status.files_outdated === 0) {
    return (
      <p className="search-index__note search-index__note--ok">
        <Icon name="check" size={15} />
        <span>
          {t("settings.fileIndex.upToDate", { files: formatNumber(status.files_total) })}
        </span>
      </p>
    );
  }
  return (
    <div className="search-index__banner" role="status">
      <Icon name="info" size={16} />
      <p>
        {t("settings.fileIndex.outdated", {
          outdated: formatNumber(status.files_outdated),
          files: formatNumber(status.files_total),
        })}
      </p>
      <Button type="button" variant="ink" size="lg" onClick={onRebuild} disabled={busy}>
        <Icon name="ring" size={16} />
        {t("settings.fileIndex.rebuildButton")}
      </Button>
    </div>
  );
}

function RebuildProgress({
  job,
  busy,
  onCancel,
  onResume,
}: {
  readonly job: FileIndexRebuildJobSchema;
  readonly busy: boolean;
  readonly onCancel: () => void;
  readonly onResume: () => void;
}) {
  const { t, formatNumber } = useI18n();
  const percent = progressPercent(job);
  const done = job.files_done + job.files_skipped;

  if (job.status === "paused") {
    const reasonKey = PAUSE_REASONS[job.error_code ?? ""] ?? "settings.fileIndex.pausedOther";
    return (
      <div className="search-index__banner search-index__banner--paused" role="status">
        <Icon name="stop" size={16} />
        <p>{t("settings.fileIndex.paused", { reason: t(reasonKey) })}</p>
        <div className="search-index__actions">
          <Button type="button" variant="ink" size="md" onClick={onResume} disabled={busy}>
            {t("settings.fileIndex.resumeButton")}
          </Button>
          <Button type="button" variant="ghost" size="md" onClick={onCancel} disabled={busy}>
            {t("settings.fileIndex.cancelButton")}
          </Button>
        </div>
      </div>
    );
  }

  let headline = t("settings.fileIndex.running");
  if (job.status === "queued") {
    headline = t("settings.fileIndex.queued");
  } else if (job.status === "cancelling") {
    headline = t("settings.fileIndex.cancelling");
  }

  return (
    <div className="search-index__progress">
      <p className="search-index__headline">{headline}</p>
      <div
        className="search-index__bar"
        role="progressbar"
        aria-label={t("settings.fileIndex.progressAria")}
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={percent}
        aria-valuetext={t("settings.fileIndex.progressFiles", {
          done: formatNumber(done),
          total: formatNumber(job.files_total),
        })}
      >
        <span style={{ width: `${percent}%` }} />
      </div>
      <p className="search-index__counts">
        {t("settings.fileIndex.progressFiles", {
          done: formatNumber(done),
          total: formatNumber(job.files_total),
        })}
      </p>
      <p className="search-index__note">
        {t("settings.fileIndex.progressDetail", {
          chunks: formatNumber(job.chunks_written),
          contexts: formatNumber(job.contexts_generated),
        })}
      </p>
      {job.status !== "cancelling" ? (
        <Button type="button" variant="ghost" size="sm" onClick={onCancel} disabled={busy}>
          <Icon name="stop" size={14} />
          {t("settings.fileIndex.cancelButton")}
        </Button>
      ) : null}
    </div>
  );
}

function LastJob({ job }: { readonly job: FileIndexRebuildJobSchema }) {
  const { t, formatNumber } = useI18n();
  let message: string;
  if (job.status === "completed") {
    message = t("settings.fileIndex.lastCompleted", {
      done: formatNumber(job.files_done),
      skipped: formatNumber(job.files_skipped),
    });
  } else if (job.status === "cancelled") {
    message = t("settings.fileIndex.lastCancelled");
  } else {
    message = t("settings.fileIndex.lastFailed");
  }
  return <p className="search-index__note search-index__note--muted">{message}</p>;
}

function RebuildConfirmDialog({
  starting,
  error,
  onClose,
  onConfirm,
}: {
  readonly starting: boolean;
  readonly error: string | null;
  readonly onClose: () => void;
  readonly onConfirm: () => void;
}) {
  const { t, formatNumber } = useI18n();
  const estimateQuery = useEstimateFileIndexRebuild(
    { scope: "outdated" },
    { query: { staleTime: 0 } },
  );
  const estimate = estimateQuery.data;

  let body = <p role="alert">{apiErrorMessage(estimateQuery.error)}</p>;
  if (estimateQuery.isPending) {
    body = <p role="status">{t("settings.fileIndex.estimating")}</p>;
  } else if (estimate) {
    body = (
      <ul className="search-index__estimate">
        <li>
          {t("settings.fileIndex.confirmFiles", {
            files: formatNumber(estimate.files),
            chunks: formatNumber(estimate.est_chunks),
          })}
        </li>
        {estimate.context_calls > 0 ? (
          <li>
            {t("settings.fileIndex.confirmCalls", {
              calls: formatNumber(estimate.context_calls),
              batches: formatNumber(estimate.embedding_batches),
            })}
          </li>
        ) : null}
        <li>
          {t("settings.fileIndex.confirmTime", {
            low: formatNumber(estimate.minutes_low),
            high: formatNumber(estimate.minutes_high),
          })}
        </li>
        {estimate.auxiliary_model_configured && estimate.files_without_context > 0 ? (
          <li>
            {t("settings.fileIndex.confirmLarge", {
              count: formatNumber(estimate.files_without_context),
            })}
          </li>
        ) : null}
        {estimate.auxiliary_model_configured ? null : (
          <li className="search-index__warn">{t("settings.fileIndex.confirmNoAux")}</li>
        )}
        <li className="search-index__muted">{t("settings.fileIndex.confirmLinks")}</li>
      </ul>
    );
  }

  return (
    <ConfirmDialog
      eyebrow={t("settings.fileIndex.confirmEyebrow")}
      title={t("settings.fileIndex.confirmTitle")}
      onClose={onClose}
      size="md"
      actions={
        <>
          <Button type="button" variant="ghost" size="sm" onClick={onClose} disabled={starting}>
            {t("settings.fileIndex.confirmCancel")}
          </Button>
          <Button
            type="button"
            variant="ink"
            size="sm"
            onClick={onConfirm}
            disabled={starting || estimateQuery.isPending}
          >
            {t("settings.fileIndex.confirmStart")}
          </Button>
        </>
      }
    >
      {body}
      {error ? (
        <p className="settings-inline-error" role="alert">
          <Icon name="info" size={15} />
          <span>{error}</span>
        </p>
      ) : null}
    </ConfirmDialog>
  );
}

function FileIndexPresetPanel({ canEdit }: { readonly canEdit: boolean }) {
  const { t } = useI18n();
  const settingsQuery = useGetFileIndexSettings({ query: { staleTime: 60_000 } });
  const settings = settingsQuery.data;

  if (!settings) {
    return (
      <Panel
        title={<PanelTitle titleKey="settings.fileIndex.presetsTitle" />}
        className="settings-panel"
      >
        {settingsQuery.isError ? (
          <p className="settings-inline-error" role="alert">
            {apiErrorMessage(settingsQuery.error)}
          </p>
        ) : (
          <div
            className="runtime-loading"
            role="status"
            aria-busy="true"
            aria-label={t("settings.fileIndex.loadReadingAria")}
          >
            <span className="settings-skeleton settings-skeleton--field" />
          </div>
        )}
      </Panel>
    );
  }
  return <PresetForm key={settings.updated_at ?? "default"} settings={settings} canEdit={canEdit} />;
}

function PresetForm({
  settings,
  canEdit,
}: {
  readonly settings: FileIndexSettingsReadSchema;
  readonly canEdit: boolean;
}) {
  const { t, formatNumber } = useI18n();
  const toast = useToast();
  const queryClient = useQueryClient();
  const invalidate = useInvalidateFileIndex();
  const formId = useId();
  const [draft, setDraft] = useState<FileIndexDraft>(() => draftFromValues(settings.config));
  const [error, setError] = useState<string | null>(null);
  // Uncontrolled after mount: typing values that happen to match a preset
  // must not collapse the section under the user's cursor.
  const [advancedOpen, setAdvancedOpen] = useState(settings.config.preset === "custom");
  const [confirmingReset, setConfirmingReset] = useState(false);

  const onSaved = (message: TranslationKey) => async (next: FileIndexSettingsReadSchema) => {
    queryClient.setQueryData(getGetFileIndexSettingsQueryKey(), next);
    setError(null);
    toast.success(t(message));
    await invalidate();
  };
  const update = useUpdateFileIndexSettings({
    mutation: {
      onSuccess: onSaved("settings.fileIndex.savedToast"),
      onError: (failure) => setError(apiErrorMessage(failure)),
    },
  });
  const reset = useResetFileIndexSettings({
    mutation: {
      onSuccess: onSaved("settings.fileIndex.resetToast"),
      onError: (failure) => {
        setConfirmingReset(false);
        setError(apiErrorMessage(failure));
      },
    },
  });

  const saving = update.isPending || reset.isPending;
  const disabled = !canEdit || saving;
  const errors = invalidFields(draft, settings.limits);
  const ranges = fieldRanges(draft, settings.limits);
  const dirty = !draftEquals(draft, settings.config);
  const canSave = canEdit && dirty && Object.keys(errors).length === 0 && !saving;
  const shapeChanged =
    canEdit &&
    (draft.chunk_unit !== settings.config.chunk_unit ||
      draft.chunk_size.trim() !== String(settings.config.chunk_size) ||
      draft.chunk_overlap.trim() !== String(settings.config.chunk_overlap));

  const choosePreset = (id: FileIndexPresetId) => {
    const preset = settings.presets.find((item) => item.id === id);
    setDraft((current) =>
      preset ? draftFromPreset(preset, current) : { ...current, preset: "custom" },
    );
    if (id === "custom") {
      setAdvancedOpen(true);
    }
  };
  const editField = (field: FileIndexField | "chunk_unit", value: string) => {
    setDraft((current) => {
      const next = { ...current, [field]: value } as FileIndexDraft;
      return { ...next, preset: matchingPreset(next, settings.presets) };
    });
  };
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (canSave) {
      update.mutate({ data: valuesFromDraft(draft) });
    }
  };

  const options: readonly FileIndexPresetId[] = ["precise", "balanced", "legacy", "custom"];
  const fields: readonly {
    readonly key: FileIndexField;
    readonly label: TranslationKey;
    readonly hint: TranslationKey;
  }[] = [
    { key: "chunk_size", label: "settings.fileIndex.sizeLabel", hint: "settings.fileIndex.sizeHint" },
    {
      key: "chunk_overlap",
      label: "settings.fileIndex.overlapLabel",
      hint: "settings.fileIndex.overlapHint",
    },
    {
      key: "file_search_top_k",
      label: "settings.fileIndex.topKLabel",
      hint: "settings.fileIndex.topKHint",
    },
    {
      key: "memory_search_top_k",
      label: "settings.fileIndex.memoryTopKLabel",
      hint: "settings.fileIndex.memoryTopKHint",
    },
    {
      key: "summary_search_top_k",
      label: "settings.fileIndex.summaryTopKLabel",
      hint: "settings.fileIndex.summaryTopKHint",
    },
  ];

  return (
    <Panel
      title={<PanelTitle titleKey="settings.fileIndex.presetsTitle" />}
      action={canEdit ? null : <Badge>{t("settings.fileIndex.presetsReadOnly")}</Badge>}
      className="settings-panel"
    >
      <form id={formId} className="search-index__form" onSubmit={submit} noValidate>
        <fieldset className="search-index__presets" disabled={disabled}>
          <legend className="visually-hidden">{t("settings.fileIndex.presetsAria")}</legend>
          {options.map((id) => (
            <label
              key={id}
              className={`search-index__preset${draft.preset === id ? " is-selected" : ""}`}
            >
              <input
                type="radio"
                name={`${formId}-preset`}
                value={id}
                checked={draft.preset === id}
                onChange={() => choosePreset(id)}
              />
              <span className="search-index__preset-text">
                <strong>{t(PRESET_TEXT[id].label)}</strong>
                <span>{t(PRESET_TEXT[id].hint)}</span>
              </span>
            </label>
          ))}
        </fieldset>

        <details
          className="search-index__advanced"
          open={advancedOpen}
          onToggle={(event) => setAdvancedOpen(event.currentTarget.open)}
        >
          <summary>{t("settings.fileIndex.advanced")}</summary>
          <fieldset className="search-index__fields runtime-grid" disabled={disabled}>
            <label className="runtime-field">
              <span className="runtime-field__label">{t("settings.fileIndex.unitLabel")}</span>
              <select
                className="runtime-input"
                value={draft.chunk_unit}
                onChange={(event) => editField("chunk_unit", event.target.value)}
              >
                <option value="tokens">{t("settings.fileIndex.unitTokens")}</option>
                <option value="chars">{t("settings.fileIndex.unitChars")}</option>
              </select>
            </label>
            {fields.map((field) => {
              const range = ranges[field.key];
              const invalid = errors[field.key];
              const hintId = `${formId}-${field.key}-hint`;
              return (
                <label key={field.key} className="runtime-field">
                  <span className="runtime-field__label">{t(field.label)}</span>
                  <input
                    className="runtime-input"
                    type="number"
                    inputMode="numeric"
                    min={range.min}
                    max={range.max}
                    step={1}
                    value={draft[field.key]}
                    aria-invalid={invalid ? true : undefined}
                    aria-describedby={hintId}
                    onChange={(event) => editField(field.key, event.target.value)}
                  />
                  <span id={hintId} className={invalid ? "runtime-field__error" : "runtime-field__hint"}>
                    {invalid
                      ? t("settings.fileIndex.errorRange", {
                          min: formatNumber(range.min),
                          max: formatNumber(range.max),
                        })
                      : t(field.hint, {
                          min: formatNumber(range.min),
                          max: formatNumber(range.max),
                        })}
                  </span>
                </label>
              );
            })}
          </fieldset>
          <p className="search-index__note search-index__note--muted">
            <Icon name="info" size={14} />
            <span>{t("settings.fileIndex.advancedNote")}</span>
          </p>
        </details>

        {shapeChanged && Object.keys(errors).length === 0 ? (
          <p className="search-index__note search-index__note--warn" role="status">
            <Icon name="info" size={14} />
            <span>{t("settings.fileIndex.shapeChangeNote")}</span>
          </p>
        ) : null}

        {error ? (
          <p className="settings-inline-error" role="alert">
            {error}
          </p>
        ) : null}

        {canEdit ? (
          <div className="search-index__actions">
            <Button
              type="button"
              variant="ghost"
              size="sm"
              onClick={() => setConfirmingReset(true)}
              disabled={saving}
            >
              {t("settings.fileIndex.reset")}
            </Button>
            <Button type="submit" variant="ink" size="sm" disabled={!canSave}>
              {t("settings.fileIndex.save")}
            </Button>
          </div>
        ) : null}
      </form>
      {confirmingReset ? (
        <ConfirmDialog
          eyebrow={t("settings.fileIndex.confirmEyebrow")}
          title={t("settings.fileIndex.resetConfirmTitle")}
          description={t("settings.fileIndex.resetConfirmBody")}
          onClose={() => {
            if (!reset.isPending) {
              setConfirmingReset(false);
            }
          }}
          actions={
            <>
              <Button
                type="button"
                variant="ghost"
                size="sm"
                onClick={() => setConfirmingReset(false)}
                disabled={reset.isPending}
              >
                {t("settings.fileIndex.confirmCancel")}
              </Button>
              <Button
                type="button"
                variant="ink"
                size="sm"
                onClick={() => {
                  if (!reset.isPending) {
                    reset.mutate();
                  }
                }}
                disabled={reset.isPending}
              >
                {t("settings.fileIndex.reset")}
              </Button>
            </>
          }
        >
          {null}
        </ConfirmDialog>
      ) : null}
    </Panel>
  );
}

function FileIndexAccountsPanel() {
  const { t, formatNumber } = useI18n();
  const toast = useToast();
  const invalidate = useInvalidateFileIndex();
  const [error, setError] = useState<string | null>(null);
  const [confirmingAll, setConfirmingAll] = useState(false);
  const accountsQuery = useListFileIndexAccountStatus({
    query: {
      refetchInterval: (query) =>
        (query.state.data ?? []).some((row) =>
          ["queued", "running", "cancelling"].includes(row.job_status ?? ""),
        )
          ? POLL_MS * 2
          : false,
    },
  });
  const rebuildAll = useStartFileIndexRebuildAll({
    mutation: {
      onSuccess: async (result) => {
        setError(null);
        setConfirmingAll(false);
        toast.success(
          t("settings.fileIndex.accountsQueuedToast", {
            queued: formatNumber(result.queued),
            active: formatNumber(result.already_active),
            upToDate: formatNumber(result.up_to_date),
          }),
        );
        await invalidate();
      },
      onError: (failure) => {
        setConfirmingAll(false);
        setError(apiErrorMessage(failure));
      },
    },
  });

  const statusLabel = (row: {
    readonly job_status: string | null;
    readonly files_done: number;
    readonly job_files_total: number;
    readonly files_outdated: number;
  }): string => {
    switch (row.job_status) {
      case "queued":
        return t("settings.fileIndex.statusQueued");
      case "running":
        return t("settings.fileIndex.statusRunning", {
          done: formatNumber(row.files_done),
          total: formatNumber(row.job_files_total),
        });
      case "paused":
        return t("settings.fileIndex.statusPaused");
      case "cancelling":
        return t("settings.fileIndex.statusCancelling");
      default:
        return row.files_outdated === 0 ? t("settings.fileIndex.accountsUpToDate") : "—";
    }
  };

  return (
    <Panel
      title={<PanelTitle titleKey="settings.fileIndex.accountsTitle" />}
      action={
        <Button
          type="button"
          variant="ghost"
          size="sm"
          onClick={() => {
            setError(null);
            setConfirmingAll(true);
          }}
          disabled={rebuildAll.isPending}
        >
          <Icon name="ring" size={14} />
          {t("settings.fileIndex.accountsRebuildAll")}
        </Button>
      }
      className="settings-panel"
    >
      <p className="settings-lede">{t("settings.fileIndex.accountsLede")}</p>
      {error ? (
        <p className="settings-inline-error" role="alert">
          {error}
        </p>
      ) : null}
      {accountsQuery.isPending ? (
        <div
          className="runtime-loading"
          role="status"
          aria-busy="true"
          aria-label={t("settings.fileIndex.loadReadingAria")}
        >
          <span className="settings-skeleton settings-skeleton--line" />
          <span className="settings-skeleton settings-skeleton--line is-short" />
        </div>
      ) : null}
      {accountsQuery.isError && !accountsQuery.data ? (
        <p className="settings-inline-error" role="alert">
          {apiErrorMessage(accountsQuery.error)}
        </p>
      ) : null}
      {accountsQuery.data ? (
        <div className="search-index__table-wrap">
          <table className="search-index__table">
            <thead>
              <tr>
                <th scope="col">{t("settings.fileIndex.accountsColAccount")}</th>
                <th scope="col">{t("settings.fileIndex.accountsColOutdated")}</th>
                <th scope="col">{t("settings.fileIndex.accountsColStatus")}</th>
              </tr>
            </thead>
            <tbody>
              {accountsQuery.data.map((row) => (
                <tr key={row.user_id}>
                  <td>{row.username}</td>
                  <td>
                    {formatNumber(row.files_outdated)} / {formatNumber(row.files_total)}
                  </td>
                  <td>{statusLabel(row)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : null}
      {confirmingAll ? (
        <ConfirmDialog
          eyebrow={t("settings.fileIndex.confirmEyebrow")}
          title={t("settings.fileIndex.accountsConfirmTitle")}
          description={t("settings.fileIndex.accountsConfirmBody")}
          onClose={() => {
            if (!rebuildAll.isPending) {
              setConfirmingAll(false);
            }
          }}
          actions={
            <>
              <Button
                type="button"
                variant="ghost"
                size="sm"
                onClick={() => setConfirmingAll(false)}
                disabled={rebuildAll.isPending}
              >
                {t("settings.fileIndex.confirmCancel")}
              </Button>
              <Button
                type="button"
                variant="ink"
                size="sm"
                onClick={() => {
                  if (!rebuildAll.isPending) {
                    rebuildAll.mutate();
                  }
                }}
                disabled={rebuildAll.isPending}
              >
                {t("settings.fileIndex.accountsConfirmStart")}
              </Button>
            </>
          }
        >
          {null}
        </ConfirmDialog>
      ) : null}
    </Panel>
  );
}
