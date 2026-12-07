import { useId, useState, type FormEvent } from "react";
import { useQueryClient } from "@tanstack/react-query";

import { Button } from "../../component/Button";
import { Icon } from "../../component/Icon";
import { Panel } from "../../component/Panel";
import { useToast } from "../../component/Toast";
import {
  getGetVectorSearchSettingsQueryKey,
  useGetVectorSearchSettings,
  useResetVectorSearchSettings,
  useUpdateVectorSearchSettings,
} from "../../generated-apis-types";
import type {
  VectorSearchSettingsReadSchema,
  VectorSearchStatusSchema,
} from "../../generated-apis-types/schemas";
import { useI18n, type TranslationKey } from "../../i18n";
import { apiErrorMessage } from "./settings-utils";
import {
  VECTOR_NUMBER_FIELDS,
  invalidVectorFields,
  reembedPercent,
  shouldPollVectorStatus,
  vectorDraftEquals,
  vectorDraftFromValues,
  vectorValuesFromDraft,
  type VectorNumberField,
  type VectorSearchDraft,
} from "./vector-search-utils";

const POLL_MS = 5_000;

const FIELD_COPY: Readonly<
  Record<VectorNumberField, { readonly label: TranslationKey; readonly hint: TranslationKey }>
> = {
  m: { label: "settings.vectorSearch.mLabel", hint: "settings.vectorSearch.mHint" },
  ef_construction: {
    label: "settings.vectorSearch.efConstructionLabel",
    hint: "settings.vectorSearch.efConstructionHint",
  },
  ef_search: {
    label: "settings.vectorSearch.efSearchLabel",
    hint: "settings.vectorSearch.efSearchHint",
  },
  max_scan_tuples: {
    label: "settings.vectorSearch.maxScanTuplesLabel",
    hint: "settings.vectorSearch.maxScanTuplesHint",
  },
  scan_mem_multiplier: {
    label: "settings.vectorSearch.scanMemLabel",
    hint: "settings.vectorSearch.scanMemHint",
  },
};

const WORKER_STATES: Readonly<Record<VectorSearchStatusSchema["worker_state"], TranslationKey>> = {
  disabled: "settings.vectorSearch.stateDisabled",
  idle: "settings.vectorSearch.stateIdle",
  reembedding: "settings.vectorSearch.stateReembedding",
  building: "settings.vectorSearch.stateBuilding",
  paused: "settings.vectorSearch.statePaused",
  unknown: "settings.vectorSearch.stateUnknown",
};

function PanelTitle() {
  const { t } = useI18n();
  return (
    <span className="settings-panel__title">
      <Icon name="layers" size={16} />
      {t("settings.vectorSearch.title")}
    </span>
  );
}

/** Root only: exact or HNSW recall, pgvector's HNSW parameters, re-embed and index status. */
export function VectorSearchPanel() {
  const { t } = useI18n();
  const settingsQuery = useGetVectorSearchSettings({
    query: {
      refetchInterval: (query) =>
        shouldPollVectorStatus(query.state.data?.status) ? POLL_MS : false,
    },
  });
  const settings = settingsQuery.data;
  if (!settings) {
    return (
      <Panel title={<PanelTitle />} className="settings-panel">
        {settingsQuery.isError ? (
          <p className="settings-inline-error" role="alert">
            {apiErrorMessage(settingsQuery.error)}
          </p>
        ) : (
          <div
            className="runtime-loading"
            role="status"
            aria-busy="true"
            aria-label={t("settings.vectorSearch.loadingAria")}
          >
            <span className="settings-skeleton settings-skeleton--field" />
          </div>
        )}
      </Panel>
    );
  }
  return (
    <Panel title={<PanelTitle />} className="settings-panel">
      <p className="settings-lede">{t("settings.vectorSearch.lede")}</p>
      <VectorStatus status={settings.status} />
      <VectorSearchForm key={settings.updated_at ?? "default"} settings={settings} />
    </Panel>
  );
}

function VectorStatus({ status }: { readonly status: VectorSearchStatusSchema }) {
  const { t, formatNumber, formatBytes } = useI18n();
  const percent = reembedPercent(status);
  const index = status.indexes.find((item) => item.name === status.wanted_index);
  let indexLine: string;
  if (status.wanted_index === null) {
    indexLine = t("settings.vectorSearch.indexNone");
  } else if (status.index_ready && index) {
    indexLine = t("settings.vectorSearch.indexReady", { size: formatBytes(index.size_bytes) });
  } else {
    indexLine = t("settings.vectorSearch.indexPending");
  }
  return (
    <div className="search-index__progress" role="status">
      <p className="search-index__headline">
        {t(WORKER_STATES[status.worker_state])}
        {status.model
          ? ` · ${t("settings.vectorSearch.model", {
              model: status.model,
              dimension: status.dimension === null ? "?" : formatNumber(status.dimension),
            })}`
          : null}
      </p>
      {status.stale_chunks > 0 ? (
        <>
          <div
            className="search-index__bar"
            role="progressbar"
            aria-label={t("settings.vectorSearch.reembedAria")}
            aria-valuemin={0}
            aria-valuemax={100}
            aria-valuenow={percent}
          >
            <span style={{ width: `${percent}%` }} />
          </div>
          <p className="search-index__counts">
            {t("settings.vectorSearch.reembedProgress", {
              stale: formatNumber(status.stale_chunks),
              accounts: formatNumber(status.stale_accounts),
              done: formatNumber(status.current_model_chunks),
            })}
          </p>
        </>
      ) : null}
      <p className="search-index__note">{indexLine}</p>
      {status.last_error_code ? (
        <p className="search-index__note search-index__note--muted">
          {t("settings.vectorSearch.lastError", { code: status.last_error_code })}
        </p>
      ) : null}
    </div>
  );
}

function VectorSearchForm({ settings }: { readonly settings: VectorSearchSettingsReadSchema }) {
  const { t, formatNumber } = useI18n();
  const toast = useToast();
  const queryClient = useQueryClient();
  const formId = useId();
  const [draft, setDraft] = useState<VectorSearchDraft>(() =>
    vectorDraftFromValues(settings.config),
  );
  const [error, setError] = useState<string | null>(null);

  const onSaved = (message: TranslationKey) => (next: VectorSearchSettingsReadSchema) => {
    queryClient.setQueryData(getGetVectorSearchSettingsQueryKey(), next);
    setError(null);
    toast.success(t(message));
  };
  const update = useUpdateVectorSearchSettings({
    mutation: {
      onSuccess: onSaved("settings.vectorSearch.savedToast"),
      onError: (failure) => setError(apiErrorMessage(failure)),
    },
  });
  const reset = useResetVectorSearchSettings({
    mutation: {
      onSuccess: onSaved("settings.vectorSearch.resetToast"),
      onError: (failure) => setError(apiErrorMessage(failure)),
    },
  });

  const saving = update.isPending || reset.isPending;
  const invalid = invalidVectorFields(draft);
  const dirty = !vectorDraftEquals(draft, settings.config);
  const canSave = dirty && invalid.size === 0 && !saving;
  const hnsw = draft.mode === "hnsw";

  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (canSave) {
      update.mutate({ data: vectorValuesFromDraft(draft) });
    }
  };

  return (
    <form id={formId} className="search-index__form" onSubmit={submit} noValidate>
      <fieldset className="search-index__fields runtime-grid" disabled={saving}>
        <label className="runtime-field">
          <span className="runtime-field__label">{t("settings.vectorSearch.modeLabel")}</span>
          <select
            className="select"
            value={draft.mode}
            onChange={(event) =>
              setDraft((current) => ({
                ...current,
                mode: event.target.value === "exact" ? "exact" : "hnsw",
              }))
            }
          >
            <option value="hnsw">{t("settings.vectorSearch.modeHnsw")}</option>
            <option value="exact">{t("settings.vectorSearch.modeExact")}</option>
          </select>
          <span className="runtime-field__hint">{t("settings.vectorSearch.modeHint")}</span>
        </label>
        <label className="runtime-field">
          <span className="runtime-field__label">
            {t("settings.vectorSearch.iterativeLabel")}
          </span>
          <select
            className="select"
            value={draft.iterative_scan}
            disabled={!hnsw}
            onChange={(event) => {
              const value = event.target.value;
              setDraft((current) => ({
                ...current,
                iterative_scan:
                  value === "off" || value === "strict_order" ? value : "relaxed_order",
              }));
            }}
          >
            <option value="relaxed_order">{t("settings.vectorSearch.iterativeRelaxed")}</option>
            <option value="strict_order">{t("settings.vectorSearch.iterativeStrict")}</option>
            <option value="off">{t("settings.vectorSearch.iterativeOff")}</option>
          </select>
          <span className="runtime-field__hint">{t("settings.vectorSearch.iterativeHint")}</span>
        </label>
        {VECTOR_NUMBER_FIELDS.map((field) => {
          const hintId = `${formId}-${field.key}-hint`;
          const bad = invalid.has(field.key);
          return (
            <label key={field.key} className="runtime-field">
              <span className="runtime-field__label">{t(FIELD_COPY[field.key].label)}</span>
              <input
                className="runtime-input"
                type="number"
                inputMode={field.step === 1 ? "numeric" : "decimal"}
                min={field.min}
                max={field.max}
                step={field.step}
                value={draft[field.key]}
                disabled={!hnsw}
                aria-invalid={bad ? true : undefined}
                aria-describedby={hintId}
                onChange={(event) =>
                  setDraft((current) => ({ ...current, [field.key]: event.target.value }))
                }
              />
              <span id={hintId} className={bad ? "runtime-field__error" : "runtime-field__hint"}>
                {t(FIELD_COPY[field.key].hint, {
                  min: formatNumber(field.min),
                  max: formatNumber(field.max),
                })}
              </span>
            </label>
          );
        })}
      </fieldset>
      <p className="search-index__note search-index__note--muted">
        <Icon name="info" size={14} />
        <span>{t("settings.vectorSearch.note")}</span>
      </p>
      {error ? (
        <p className="settings-inline-error" role="alert">
          {error}
        </p>
      ) : null}
      <div className="search-index__actions">
        <Button
          type="button"
          variant="ghost"
          size="sm"
          onClick={() => reset.mutate()}
          disabled={saving}
        >
          {t("settings.vectorSearch.reset")}
        </Button>
        <Button type="submit" variant="ink" size="sm" disabled={!canSave}>
          {t("settings.vectorSearch.save")}
        </Button>
      </div>
    </form>
  );
}
