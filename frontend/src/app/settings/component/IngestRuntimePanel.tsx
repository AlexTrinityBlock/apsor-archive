import {
  useEffect,
  useRef,
  useState,
  type FormEvent,
} from "react";

import { useI18n, type Translate, type TranslationKey } from "../../i18n";
import { Badge } from "../../component/Badge";
import { Icon } from "../../component/Icon";
import { Panel } from "../../component/Panel";
import {
  RuntimeActions,
  RuntimeError,
  RuntimeGroup,
  RuntimeNumberField,
  RuntimeStatus,
  RuntimeTextField,
  type RuntimeNumberSpec,
} from "./RuntimeControls";

/** The ingestion worker bounds applied to the next loop or job. */
export interface IngestRuntimeValues {
  readonly poll_seconds: number;
  readonly extract_workers: number;
  readonly max_inflight_jobs: number;
  readonly embedding_concurrency: number;
  readonly vision_description_language: string;
  /** The per-file upload limit in bytes; the editor shows whole MB. */
  readonly max_upload_bytes: number;
}

/** Props for the presentational panel; persistence stays with the page. */
export interface IngestRuntimePanelProps {
  readonly values: IngestRuntimeValues;
  readonly defaults: IngestRuntimeValues;
  readonly source: "database" | "default";
  readonly updatedAt: string | null;
  readonly saving: boolean;
  readonly error: string | null;
  readonly onSave: (values: IngestRuntimeValues) => void;
  readonly onReset: () => void;
  readonly className?: string;
}

type ValueField = keyof IngestRuntimeValues;
type NumericField = Exclude<
  ValueField,
  "vision_description_language" | "max_upload_bytes"
>;
type DraftValues = { readonly [Key in ValueField]: string };

interface NumericFieldSpec
  extends Omit<RuntimeNumberSpec, "label" | "unit" | "hint"> {
  readonly key: NumericField | "max_upload_bytes";
  readonly labelKey: TranslationKey;
  readonly unitKey: TranslationKey;
  readonly hintKey: TranslationKey;
}

const WORKER_FIELDS: readonly NumericFieldSpec[] = [
  {
    key: "poll_seconds",
    labelKey: "settings.ingest.fieldPollSecondsLabel",
    unitKey: "settings.ingest.fieldPollSecondsUnit",
    min: 0.25,
    max: 30,
    step: 0.25,
    integer: false,
    hintKey: "settings.ingest.fieldPollSecondsHint",
  },
  {
    key: "extract_workers",
    labelKey: "settings.ingest.fieldExtractThreadsLabel",
    unitKey: "settings.ingest.fieldExtractThreadsUnit",
    min: 1,
    max: 8,
    step: 1,
    integer: true,
    hintKey: "settings.ingest.fieldExtractThreadsHint",
  },
  {
    key: "max_inflight_jobs",
    labelKey: "settings.ingest.fieldMaxInflightLabel",
    unitKey: "settings.ingest.fieldMaxInflightUnit",
    min: 1,
    max: 4,
    step: 1,
    integer: true,
    hintKey: "settings.ingest.fieldMaxInflightHint",
  },
  {
    key: "embedding_concurrency",
    labelKey: "settings.ingest.fieldEmbeddingConcurrencyLabel",
    unitKey: "settings.ingest.fieldEmbeddingConcurrencyUnit",
    min: 1,
    max: 32,
    step: 1,
    integer: true,
    hintKey: "settings.ingest.fieldEmbeddingConcurrencyHint",
  },
];

/** The upload limit is stored in bytes and edited in whole MB (MiB). */
const BYTES_PER_MB = 1024 * 1024;

const UPLOAD_LIMIT_FIELD: NumericFieldSpec = {
  key: "max_upload_bytes",
  labelKey: "settings.ingest.fieldUploadLimitLabel",
  unitKey: "settings.ingest.fieldUploadLimitUnit",
  min: 1,
  max: 1024,
  step: 1,
  integer: true,
  hintKey: "settings.ingest.fieldUploadLimitHint",
};

function bytesToMb(bytes: number): number {
  return Math.round(bytes / BYTES_PER_MB);
}

const VISION_LANGUAGE_MAX_CHARS = 80;

/**
 * Canonical English language names offered as suggestions. The stored value is
 * never localized; the input remains free text.
 */
const VISION_LANGUAGE_SUGGESTIONS: readonly string[] = [
  "English",
  "Traditional Chinese",
  "Simplified Chinese",
  "Japanese",
  "Korean",
  "Spanish",
  "French",
  "German",
];

function localizeSpec(
  spec: NumericFieldSpec,
  t: Translate,
): NumericFieldSpec & RuntimeNumberSpec {
  return {
    ...spec,
    label: t(spec.labelKey),
    unit: t(spec.unitKey),
    hint: t(spec.hintKey),
  };
}

/** Every numeric field; the upload limit's draft is in MB, the others' as stored. */
const ALL_FIELD_SPECS: readonly NumericFieldSpec[] = [
  ...WORKER_FIELDS,
  UPLOAD_LIMIT_FIELD,
];

/** A numeric field's stored value in the unit its draft is typed in. */
function draftUnitValue(values: IngestRuntimeValues, key: NumericFieldSpec["key"]): number {
  return key === "max_upload_bytes" ? bytesToMb(values.max_upload_bytes) : values[key];
}

const VALUE_KEYS: readonly ValueField[] = [
  "poll_seconds",
  "extract_workers",
  "max_inflight_jobs",
  "embedding_concurrency",
  "vision_description_language",
  "max_upload_bytes",
];

function toDraft(values: IngestRuntimeValues): DraftValues {
  return {
    poll_seconds: String(values.poll_seconds),
    extract_workers: String(values.extract_workers),
    max_inflight_jobs: String(values.max_inflight_jobs),
    embedding_concurrency: String(values.embedding_concurrency),
    vision_description_language: values.vision_description_language,
    max_upload_bytes: String(bytesToMb(values.max_upload_bytes)),
  };
}

function fromDraft(draft: DraftValues): IngestRuntimeValues {
  return {
    poll_seconds: Number(draft.poll_seconds),
    extract_workers: Number(draft.extract_workers),
    max_inflight_jobs: Number(draft.max_inflight_jobs),
    embedding_concurrency: Number(draft.embedding_concurrency),
    vision_description_language: draft.vision_description_language.trim(),
    max_upload_bytes: Number(draft.max_upload_bytes) * BYTES_PER_MB,
  };
}

function valuesKey(values: IngestRuntimeValues): string {
  return VALUE_KEYS.map((key) => `${key}=${String(values[key])}`).join("|");
}

function draftMatchesValues(
  draft: DraftValues,
  values: IngestRuntimeValues,
): boolean {
  const numbersMatch = ALL_FIELD_SPECS.every((spec) => {
    const raw = draft[spec.key].trim();
    return raw.length > 0 && Number(raw) === draftUnitValue(values, spec.key);
  });
  if (!numbersMatch) {
    return false;
  }
  return (
    draft.vision_description_language.trim() ===
    values.vision_description_language.trim()
  );
}

interface ValidationResult {
  readonly fieldErrors: Partial<Record<ValueField, string>>;
  readonly parsed: IngestRuntimeValues | null;
}

function validateDraft(
  draft: DraftValues,
  t: Translate,
  formatNumber: (value: number) => string,
): ValidationResult {
  const fieldErrors: Partial<Record<ValueField, string>> = {};

  for (const spec of ALL_FIELD_SPECS) {
    const raw = draft[spec.key].trim();
    if (raw.length === 0) {
      fieldErrors[spec.key] = t("settings.runtime.errors.required");
      continue;
    }
    const parsed = Number(raw);
    if (spec.integer && !Number.isInteger(parsed)) {
      fieldErrors[spec.key] = t("settings.runtime.errors.wholeNumber");
      continue;
    }
    if (!Number.isFinite(parsed)) {
      fieldErrors[spec.key] = t("settings.runtime.errors.number");
      continue;
    }
    if (parsed < spec.min || parsed > spec.max) {
      fieldErrors[spec.key] = t("settings.runtime.errors.range", {
        min: formatNumber(spec.min),
        max: formatNumber(spec.max),
      });
    }
  }

  const language = draft.vision_description_language.trim();
  if (language.length === 0) {
    fieldErrors.vision_description_language = t(
      "settings.runtime.errors.required",
    );
  } else if (language.length > VISION_LANGUAGE_MAX_CHARS) {
    fieldErrors.vision_description_language = t(
      "settings.runtime.errors.maxLength",
      { max: formatNumber(VISION_LANGUAGE_MAX_CHARS) },
    );
  }

  const hasErrors = Object.keys(fieldErrors).length > 0;
  return {
    fieldErrors,
    parsed: hasErrors ? null : fromDraft(draft),
  };
}

/**
 * Presentational editor for the ingestion worker settings.
 *
 * The component owns only a draft copy. Saving, resetting, and refetching stay
 * with the parent, which passes the persisted values back through `values`.
 */
export function IngestRuntimePanel({
  values,
  defaults,
  source,
  updatedAt,
  saving,
  error,
  onSave,
  onReset,
  className,
}: IngestRuntimePanelProps) {
  const { t, formatNumber } = useI18n();
  const [draft, setDraft] = useState<DraftValues>(() => toDraft(values));
  const [confirmingReset, setConfirmingReset] = useState(false);

  const currentValuesKey = valuesKey(values);
  const syncedValuesKey = useRef(currentValuesKey);

  useEffect(() => {
    if (syncedValuesKey.current === currentValuesKey) {
      return;
    }
    syncedValuesKey.current = currentValuesKey;
    setDraft(toDraft(values));
    setConfirmingReset(false);
  }, [currentValuesKey, values]);

  const validation = validateDraft(draft, t, formatNumber);
  const isDirty = !draftMatchesValues(draft, values);
  const isInvalid = Object.keys(validation.fieldErrors).length > 0;
  const canSave = isDirty && !isInvalid && !saving;

  const workerFields = WORKER_FIELDS.map((spec) => localizeSpec(spec, t));
  const uploadField = localizeSpec(UPLOAD_LIMIT_FIELD, t);

  const updateField = (field: ValueField, next: string) => {
    setDraft((current) => ({ ...current, [field]: next }));
  };

  const handleSubmit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!canSave || validation.parsed === null) {
      return;
    }
    onSave(validation.parsed);
  };

  const confirmReset = () => {
    setConfirmingReset(false);
    onReset();
  };

  const panelClassName = ["settings-panel", "runtime-panel", className]
    .filter(Boolean)
    .join(" ");

  return (
    <Panel
      title={
        <span className="settings-panel__title">
          <Icon name="layers" size={16} />
          {t("settings.ingest.title")}
        </span>
      }
      action={
        <Badge>
          {t("settings.ingest.badge", {
            threads: formatNumber(values.extract_workers),
          })}
        </Badge>
      }
      className={panelClassName}
    >
      <p className="settings-lede">{t("settings.ingest.lede")}</p>

      <RuntimeStatus
        source={source}
        updatedAt={updatedAt}
        summary={t("settings.ingest.statusSummary", {
          poll: formatNumber(values.poll_seconds),
          threads: formatNumber(values.extract_workers),
          inflight: formatNumber(values.max_inflight_jobs),
        })}
        dirty={isDirty}
      />

      <div className="runtime-warning" role="note">
        <Icon name="info" size={15} />
        <span>{t("settings.ingest.warning")}</span>
      </div>

      <p className="settings-lede">
        <a href="#settings-search-index">{t("settings.ingest.chunkingMoved")}</a>
      </p>

      <form
        className="runtime-form"
        onSubmit={handleSubmit}
        aria-busy={saving}
        noValidate
      >
        <div className="runtime-groups">
          <RuntimeGroup
            slot={t("settings.ingest.groupWorkerSlot")}
            title={t("settings.ingest.groupWorkerTitle")}
            description={t("settings.ingest.groupWorkerDescription")}
          >
            {workerFields.map((spec) => (
              <RuntimeNumberField
                key={spec.key}
                spec={spec}
                value={draft[spec.key]}
                defaultValue={draftUnitValue(defaults, spec.key)}
                disabled={saving}
                error={validation.fieldErrors[spec.key]}
                onValueChange={(next) => updateField(spec.key, next)}
              />
            ))}
          </RuntimeGroup>

          <RuntimeGroup
            slot={t("settings.ingest.groupVisionSlot")}
            title={t("settings.ingest.groupVisionTitle")}
            description={t("settings.ingest.groupVisionDescription")}
          >
            <RuntimeTextField
              label={t("settings.ingest.fieldVisionLanguageLabel")}
              value={draft.vision_description_language}
              hint={t("settings.ingest.fieldVisionLanguageHint", {
                default: defaults.vision_description_language,
                max: formatNumber(VISION_LANGUAGE_MAX_CHARS),
              })}
              disabled={saving}
              error={validation.fieldErrors.vision_description_language}
              suggestions={VISION_LANGUAGE_SUGGESTIONS}
              wide
              onValueChange={(next) =>
                updateField("vision_description_language", next)
              }
            />
          </RuntimeGroup>

          <RuntimeGroup
            slot={t("settings.ingest.groupUploadSlot")}
            title={t("settings.ingest.groupUploadTitle")}
            description={t("settings.ingest.groupUploadDescription")}
          >
            <RuntimeNumberField
              spec={uploadField}
              value={draft.max_upload_bytes}
              defaultValue={draftUnitValue(defaults, "max_upload_bytes")}
              disabled={saving}
              error={validation.fieldErrors.max_upload_bytes}
              onValueChange={(next) => updateField("max_upload_bytes", next)}
            />
          </RuntimeGroup>
        </div>

        {error ? <RuntimeError message={error} /> : null}

        <RuntimeActions
          saving={saving}
          canSave={canSave}
          dirty={isDirty}
          invalid={isInvalid}
          confirmingReset={confirmingReset}
          onRequestReset={() => setConfirmingReset(true)}
          onCancelReset={() => setConfirmingReset(false)}
          onConfirmReset={confirmReset}
        />
      </form>
    </Panel>
  );
}
