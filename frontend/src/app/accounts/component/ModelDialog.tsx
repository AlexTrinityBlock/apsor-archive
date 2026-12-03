import { useId, useState } from "react";

import { Badge } from "../../component/Badge";
import { Button } from "../../component/Button";
import { Icon } from "../../component/Icon";
import {
  useListChatEndpoints,
  useListChatModels,
  useProbeChatEndpoint,
} from "../../generated-apis-types";
import type {
  AccountSchema,
  ChatEndpointSchema,
  ModelAssignmentSchema,
  ModelAssignmentUpdateSchema,
  ModelCatalogEntrySchema,
} from "../../generated-apis-types/schemas";
import { useApiErrorMessage, useI18n, type TranslationKey } from "../../i18n";
import { AccountDialog } from "./AccountDialog";
import "../accounts.css";

type Slot = "primary" | "auxiliary";
type Connection = Slot | "primaryBackup" | "auxiliaryBackup";

const CONTEXT_WINDOW_MIN = 8_000;
const CONTEXT_WINDOW_MAX = 2_000_000;
const THRESHOLD_MIN = 1_000;
const THRESHOLD_MAX = 1_000_000;

const EFFORT_HINTS: Readonly<Record<string, readonly string[]>> = {
  anthropic: ["low", "medium", "high", "xhigh", "max"],
  deepseek: ["low", "high", "max", "none"],
  "openai-compatible": [
    "none",
    "minimal",
    "low",
    "medium",
    "high",
    "xhigh",
    "max",
  ],
};

const EFFORT_HINT_KEYS: Readonly<Record<string, TranslationKey>> = {
  anthropic: "core.accounts.modelEffortHintsAnthropic",
  deepseek: "core.accounts.modelEffortHintsDeepSeek",
  "openai-compatible": "core.accounts.modelEffortHintsOpenAI",
};

const WARNING_KEYS: Readonly<Record<string, TranslationKey>> = {
  unknown_model: "core.accounts.modelWarningUnknownModel",
  provider_family_mismatch: "core.accounts.modelWarningFamilyMismatch",
  window_above_catalog: "core.accounts.modelWarningWindowAboveCatalog",
  long_prompt_step: "core.accounts.modelWarningLongPromptStep",
  aux_inherited_from_primary: "core.accounts.modelWarningAuxInherited",
  backup_unusable: "core.accounts.modelWarningBackupUnusable",
};

const DEGRADED_KEYS: Readonly<Record<string, TranslationKey>> = {
  no_active_provider: "core.accounts.modelDegradedNoProvider",
  provider_inactive: "core.accounts.modelDegradedProviderInactive",
  aux_no_active_provider: "core.accounts.modelDegradedAuxNoProvider",
  invalid_threshold: "core.accounts.modelDegradedInvalidThreshold",
};

interface SlotTestState {
  readonly status: "idle" | "testing" | "ok" | "error";
  readonly fingerprint: string | null;
  readonly latencyMs: number | null;
  readonly resolvedModel: string | null;
  readonly detail: string | null;
}

const IDLE_TEST: SlotTestState = {
  status: "idle",
  fingerprint: null,
  latencyMs: null,
  resolvedModel: null,
  detail: null,
};

interface BudgetParse {
  readonly window: number | null;
  readonly threshold: number | null;
  readonly error: "range" | "order" | null;
}

interface InitialForm {
  readonly inheritedAux: boolean;
  readonly primaryEndpointId: string;
  readonly primaryModel: string;
  readonly primaryEffort: string;
  readonly auxEndpointId: string;
  readonly auxModel: string;
  readonly auxEffort: string;
  readonly windowText: string;
  readonly thresholdText: string;
  readonly initialPrimaryFingerprint: string;
  readonly initialAuxFingerprint: string;
  readonly inheritedAuxBackup: boolean;
  readonly primaryBackup: BackupFields;
  readonly auxBackup: BackupFields;
  readonly initialPrimaryBackupFingerprint: string;
  readonly initialAuxBackupFingerprint: string;
}

/** One optional backup connection; all three empty means "no backup". */
interface BackupFields {
  readonly endpointId: string;
  readonly model: string;
  readonly effort: string;
}

const EMPTY_BACKUP: BackupFields = { endpointId: "", model: "", effort: "" };

/** Whether any backup field is filled; an empty effort alone does not count. */
function backupSet(backup: BackupFields): boolean {
  return backup.endpointId.length > 0 || backup.model.trim().length > 0;
}

/** A backup is valid when it is fully empty or names an endpoint and a model. */
function backupIncomplete(backup: BackupFields): boolean {
  return (
    backupSet(backup) &&
    (backup.endpointId.length === 0 || backup.model.trim().length === 0)
  );
}

function backupFingerprint(backup: BackupFields): string {
  return backupSet(backup)
    ? fingerprint(backup.endpointId, backup.model, backup.effort)
    : "";
}

function parseInteger(
  raw: string,
  min: number,
  max: number,
): number | null | "invalid" {
  const trimmed = raw.trim();
  if (trimmed.length === 0) {
    return null;
  }
  if (!/^\d+$/.test(trimmed)) {
    return "invalid";
  }
  const value = Number(trimmed);
  if (!Number.isSafeInteger(value) || value < min || value > max) {
    return "invalid";
  }
  return value;
}

function parseBudget(windowText: string, thresholdText: string): BudgetParse {
  const window = parseInteger(
    windowText,
    CONTEXT_WINDOW_MIN,
    CONTEXT_WINDOW_MAX,
  );
  const threshold = parseInteger(thresholdText, THRESHOLD_MIN, THRESHOLD_MAX);
  if (window === "invalid" || threshold === "invalid") {
    return { window: null, threshold: null, error: "range" };
  }
  if (window !== null && threshold !== null && threshold >= window) {
    return { window, threshold, error: "order" };
  }
  return { window, threshold, error: null };
}

function fingerprint(
  endpointId: string,
  model: string,
  effort: string,
): string {
  return `${endpointId}|${model.trim()}|${effort.trim()}`;
}

function numericText(value: number | null): string {
  return value === null ? "" : String(value);
}

function createInitialForm(assignment: ModelAssignmentSchema): InitialForm {
  const inheritedAux = assignment.warnings.includes(
    "aux_inherited_from_primary",
  );
  const primaryEndpointId = numericText(assignment.chat_provider_config_id);
  const primaryModel = assignment.effective_chat_model ?? "";
  const primaryEffort = assignment.effective_chat_effort ?? "";
  const auxEndpointId = inheritedAux
    ? primaryEndpointId
    : numericText(assignment.aux_provider_config_id);
  const auxModel = assignment.effective_aux_model ?? "";
  const auxEffort =
    assignment.effective_aux_effort ?? assignment.aux_reasoning_effort ?? "";
  const primaryBackup: BackupFields = {
    endpointId: numericText(assignment.chat_backup_provider_config_id),
    model: assignment.effective_chat_backup_model ?? "",
    effort: assignment.effective_chat_backup_effort ?? "",
  };
  // While the auxiliary slot inherits the primary, the auxiliary backup may
  // inherit the primary backup too: the server reports it only as effective
  // values, so the endpoint comes from the primary backup row.
  const inheritedAuxBackup =
    assignment.aux_backup_provider_config_id === null &&
    assignment.aux_backup_model === null &&
    assignment.effective_aux_backup_model !== null;
  const auxBackup: BackupFields = {
    endpointId: inheritedAuxBackup
      ? primaryBackup.endpointId
      : numericText(assignment.aux_backup_provider_config_id),
    model: assignment.effective_aux_backup_model ?? "",
    effort: assignment.effective_aux_backup_effort ?? "",
  };
  return {
    inheritedAux,
    primaryEndpointId,
    primaryModel,
    primaryEffort,
    auxEndpointId,
    auxModel,
    auxEffort,
    windowText: numericText(assignment.effective_context_window_tokens),
    thresholdText: numericText(
      assignment.effective_compaction_threshold_tokens,
    ),
    initialPrimaryFingerprint: fingerprint(
      primaryEndpointId,
      primaryModel,
      primaryEffort,
    ),
    // An inherited auxiliary pair has no stored connection fingerprint, so the
    // server probes it on the first save that makes it explicit. Match that:
    // the prefilled slot counts as changed until it is tested.
    initialAuxFingerprint: inheritedAux
      ? ""
      : fingerprint(auxEndpointId, auxModel, auxEffort),
    inheritedAuxBackup,
    primaryBackup,
    auxBackup,
    initialPrimaryBackupFingerprint: backupFingerprint(primaryBackup),
    // Like the inherited auxiliary pair, an inherited backup is tested before
    // the first save that makes it explicit.
    initialAuxBackupFingerprint: inheritedAuxBackup
      ? "inherited"
      : backupFingerprint(auxBackup),
  };
}

function endpointLabel(endpoint: ChatEndpointSchema): string {
  return [endpoint.label, endpoint.provider, endpoint.base_url_host]
    .filter((part): part is string => Boolean(part))
    .join(" · ");
}

function effortHintKey(provider: string): TranslationKey {
  return EFFORT_HINT_KEYS[provider] ?? "core.accounts.modelEffortHintsOther";
}

function effortSuggestions(provider: string): readonly string[] {
  return EFFORT_HINTS[provider] ?? EFFORT_HINTS["openai-compatible"];
}

function modelOptionLabel(
  entry: ModelCatalogEntrySchema,
  priceLabel: (input: string, output: string) => string,
): string {
  const parts = [entry.display_name];
  if (entry.tier !== null) {
    parts.push(entry.tier);
  }
  if (entry.pricing !== null) {
    parts.push(
      priceLabel(
        String(entry.pricing.input),
        String(entry.pricing.output),
      ),
    );
  }
  return parts.join(" · ");
}

interface CanSaveInput {
  readonly submitting: boolean;
  readonly probing: boolean;
  readonly endpointsReady: boolean;
  readonly primaryComplete: boolean;
  readonly auxComplete: boolean;
  readonly budgetError: BudgetParse["error"];
  readonly primaryChanged: boolean;
  readonly primaryTested: boolean;
  readonly auxChanged: boolean;
  readonly auxTested: boolean;
  readonly backupIncomplete: boolean;
  readonly backupNeedsTest: boolean;
}

function canSave(input: CanSaveInput): boolean {
  if (input.submitting || input.probing || !input.endpointsReady) {
    return false;
  }
  if (!input.primaryComplete || !input.auxComplete) {
    return false;
  }
  if (input.budgetError !== null) {
    return false;
  }
  if (input.primaryChanged && !input.primaryTested) {
    return false;
  }
  if (input.auxChanged && !input.auxTested) {
    return false;
  }
  if (input.backupIncomplete || input.backupNeedsTest) {
    return false;
  }
  return true;
}

interface SaveBlockInput {
  readonly endpointsReady: boolean;
  readonly primaryComplete: boolean;
  readonly auxComplete: boolean;
  readonly budgetError: BudgetParse["error"];
  readonly primaryNeedsTest: boolean;
  readonly auxNeedsTest: boolean;
  readonly backupIncomplete: boolean;
  readonly backupNeedsTest: boolean;
  readonly probing: boolean;
}

/** Explain exactly what still blocks the save, in the order the user sees it. */
function resolveSaveBlock(input: SaveBlockInput): SaveBlockReason | null {
  if (!input.endpointsReady) {
    return { key: "core.accounts.modelSaveNeedsEndpoints" };
  }
  if (!input.primaryComplete) {
    return { key: "core.accounts.modelSaveNeedsPrimaryFields" };
  }
  if (!input.auxComplete) {
    return { key: "core.accounts.modelSaveNeedsAuxFields" };
  }
  if (input.budgetError === "order") {
    return { key: "core.accounts.modelSaveNeedsBudgetOrder" };
  }
  if (input.budgetError === "range") {
    return { key: "core.accounts.modelSaveNeedsBudgetRange" };
  }
  if (input.primaryNeedsTest && input.auxNeedsTest) {
    return { key: "core.accounts.modelSaveNeedsBothTests" };
  }
  if (input.primaryNeedsTest) {
    return { key: "core.accounts.modelSaveNeedsPrimaryTest" };
  }
  if (input.auxNeedsTest) {
    return { key: "core.accounts.modelSaveNeedsAuxTest" };
  }
  if (input.backupIncomplete) {
    return { key: "core.accounts.modelSaveNeedsBackupFields" };
  }
  if (input.backupNeedsTest) {
    return { key: "core.accounts.modelSaveNeedsBackupTest" };
  }
  if (input.probing) {
    return { key: "core.accounts.modelSaveWaitingForTest" };
  }
  return null;
}

interface BuildPayloadInput {
  readonly primaryEndpointId: string;
  readonly primaryModel: string;
  readonly primaryEffort: string;
  readonly auxEndpointId: string;
  readonly auxModel: string;
  readonly auxEffort: string;
  readonly primaryBackup: BackupFields;
  readonly auxBackup: BackupFields;
  readonly budget: BudgetParse;
}

function trimmedOrNull(value: string): string | null {
  const trimmed = value.trim();
  return trimmed.length > 0 ? trimmed : null;
}

interface BuildPayloadResult {
  readonly payload: ModelAssignmentUpdateSchema | null;
  readonly errorKey: TranslationKey | null;
}

function buildPayload(input: BuildPayloadInput): BuildPayloadResult {
  if (input.budget.error === "range") {
    return { payload: null, errorKey: "core.accounts.modelBudgetInvalid" };
  }
  if (input.budget.error === "order") {
    return { payload: null, errorKey: "core.accounts.modelThresholdOrder" };
  }
  return {
    payload: {
      chat_provider_config_id: Number(input.primaryEndpointId),
      chat_model: input.primaryModel.trim(),
      chat_reasoning_effort:
        input.primaryEffort.trim().length > 0
          ? input.primaryEffort.trim()
          : null,
      aux_provider_config_id: Number(input.auxEndpointId),
      aux_model: input.auxModel.trim(),
      aux_reasoning_effort:
        input.auxEffort.trim().length > 0 ? input.auxEffort.trim() : null,
      context_window_tokens: input.budget.window,
      compaction_threshold_tokens: input.budget.threshold,
      chat_backup_provider_config_id: backupSet(input.primaryBackup)
        ? Number(input.primaryBackup.endpointId)
        : null,
      chat_backup_model: backupSet(input.primaryBackup)
        ? trimmedOrNull(input.primaryBackup.model)
        : null,
      chat_backup_reasoning_effort: backupSet(input.primaryBackup)
        ? trimmedOrNull(input.primaryBackup.effort)
        : null,
      aux_backup_provider_config_id: backupSet(input.auxBackup)
        ? Number(input.auxBackup.endpointId)
        : null,
      aux_backup_model: backupSet(input.auxBackup)
        ? trimmedOrNull(input.auxBackup.model)
        : null,
      aux_backup_reasoning_effort: backupSet(input.auxBackup)
        ? trimmedOrNull(input.auxBackup.effort)
        : null,
    },
    errorKey: null,
  };
}

interface SlotTestLineProps {
  readonly test: SlotTestState;
}

/** The last probe result for one slot, never a blocking error. */
function SlotTestLine({ test }: SlotTestLineProps) {
  const { t, formatNumber } = useI18n();
  if (test.status === "testing") {
    return (
      <p className="accounts-model__test is-testing" role="status">
        <Icon name="ring" size={13} />
        {t("core.accounts.modelTesting")}
      </p>
    );
  }
  if (test.status === "ok") {
    return (
      <p className="accounts-model__test is-ok" role="status">
        <Icon name="check" size={13} />
        {test.resolvedModel
          ? t("core.accounts.modelTestOk", {
              latency: formatNumber(test.latencyMs ?? 0),
              model: test.resolvedModel,
            })
          : t("core.accounts.modelTestOkNoModel", {
              latency: formatNumber(test.latencyMs ?? 0),
            })}
      </p>
    );
  }
  if (test.status === "error") {
    return (
      <p className="accounts-model__test is-error" role="alert">
        <Icon name="info" size={13} />
        {t("core.accounts.modelTestFailed")}
        {test.detail ? ` — ${test.detail}` : null}
      </p>
    );
  }
  return null;
}

/** The heading and description of one slot or its backup. */
function slotHeading(
  slot: Slot,
  backup: boolean,
  t: (key: TranslationKey) => string,
): { readonly title: string; readonly description: string } {
  if (backup) {
    return {
      title: t(
        slot === "primary"
          ? "core.accounts.modelBackupTitlePrimary"
          : "core.accounts.modelBackupTitleAuxiliary",
      ),
      description: t("core.accounts.modelBackupDescription"),
    };
  }
  return {
    title: t(
      slot === "primary"
        ? "core.accounts.modelSlotPrimaryTitle"
        : "core.accounts.modelSlotAuxiliaryTitle",
    ),
    description: t(
      slot === "primary"
        ? "core.accounts.modelSlotPrimaryDescription"
        : "core.accounts.modelSlotAuxiliaryDescription",
    ),
  };
}

interface SlotFieldsProps {
  readonly idPrefix: string;
  readonly slot: Slot;
  readonly endpoints: readonly ChatEndpointSchema[];
  readonly catalog: readonly ModelCatalogEntrySchema[];
  readonly endpointId: string;
  readonly model: string;
  readonly effort: string;
  readonly endpointLabelOverride: string | null;
  readonly test: SlotTestState;
  readonly disabled: boolean;
  readonly testing: boolean;
  readonly effortRequired: boolean;
  readonly needsTest: boolean;
  readonly onEndpointChange: (value: string) => void;
  readonly onModelChange: (value: string) => void;
  readonly onEffortChange: (value: string) => void;
  readonly onTest: () => void;
  /** Render the optional backup connection of ``slot`` instead of the slot. */
  readonly backup?: boolean;
  readonly onClear?: () => void;
}

/** Remove one backup connection; shown only while a backup field is filled. */
function BackupClearButton({
  visible,
  disabled,
  onClear,
}: {
  readonly visible: boolean;
  readonly disabled: boolean;
  readonly onClear: (() => void) | undefined;
}) {
  const { t } = useI18n();
  if (!visible || onClear === undefined) {
    return null;
  }
  return (
    <Button
      type="button"
      variant="ghost"
      size="sm"
      onClick={onClear}
      disabled={disabled}
    >
      {t("core.accounts.modelBackupClear")}
    </Button>
  );
}

/**
 * One endpoint/model/effort slot. Both model and effort are free text; the
 * datalists are suggestions only and never a closed list.
 */
function SlotFields({
  idPrefix,
  slot,
  endpoints,
  catalog,
  endpointId,
  model,
  effort,
  endpointLabelOverride,
  test,
  disabled,
  testing,
  effortRequired,
  needsTest,
  onEndpointChange,
  onModelChange,
  onEffortChange,
  onTest,
  backup = false,
  onClear,
}: SlotFieldsProps) {
  const { t } = useI18n();
  const endpoint = endpoints.find((item) => String(item.id) === endpointId);
  const provider = endpoint?.provider ?? "";
  const trimmedModel = model.trim();
  const spec = catalog.find((entry) => entry.model === trimmedModel);
  const currentFingerprint = fingerprint(endpointId, model, effort);
  const visibleTest =
    test.fingerprint === currentFingerprint ? test : IDLE_TEST;
  const familyMismatch =
    spec !== undefined &&
    provider.length > 0 &&
    provider !== "none" &&
    provider !== "openai-compatible" &&
    spec.provider !== provider;
  const fieldKey = backup ? `${slot}-backup` : slot;
  const endpointFieldId = `${idPrefix}-${fieldKey}-endpoint`;
  const modelFieldId = `${idPrefix}-${fieldKey}-model`;
  const effortFieldId = `${idPrefix}-${fieldKey}-effort`;
  const modelListId = `${idPrefix}-${fieldKey}-models`;
  const effortListId = `${idPrefix}-${fieldKey}-efforts`;
  const { title, description } = slotHeading(slot, backup, t);
  const hasValue = endpointId.length > 0 || trimmedModel.length > 0;
  const unavailableLabel = endpointLabelOverride ?? endpointId;

  return (
    <fieldset
      className={
        backup
          ? "accounts-model__slot accounts-model__slot--backup"
          : "accounts-model__slot"
      }
    >
      <legend className="accounts-model__slot-title">{title}</legend>
      <p className="accounts-model__slot-description">{description}</p>

      <label className="field" htmlFor={endpointFieldId}>
        <span className="field-label">{t("core.accounts.modelEndpoint")}</span>
        <select
          id={endpointFieldId}
          className="select"
          value={endpointId}
          onChange={(event) => onEndpointChange(event.target.value)}
          disabled={disabled || endpoints.length === 0}
          data-autofocus={slot === "primary" && !backup ? true : undefined}
        >
          <option value="">
            {backup
              ? t("core.accounts.modelBackupNone")
              : t("core.accounts.modelEndpointPlaceholder")}
          </option>
          {endpoints.map((item) => (
            <option key={item.id} value={String(item.id)}>
              {endpointLabel(item)}
            </option>
          ))}
          {endpointId.length > 0 && endpoint === undefined ? (
            <option value={endpointId}>
              {t("core.accounts.modelEndpointUnavailable", {
                label: unavailableLabel,
              })}
            </option>
          ) : null}
        </select>
      </label>

      <label className="field" htmlFor={modelFieldId}>
        <span className="field-label">{t("core.accounts.modelName")}</span>
        <input
          id={modelFieldId}
          className="input"
          type="text"
          value={model}
          list={modelListId}
          maxLength={128}
          spellCheck={false}
          autoCapitalize="none"
          autoComplete="off"
          disabled={disabled}
          onChange={(event) => onModelChange(event.target.value)}
        />
        <datalist id={modelListId}>
          {catalog.map((entry) => (
            <option
              key={entry.model}
              value={entry.model}
              label={modelOptionLabel(entry, (input, output) =>
                t("core.accounts.modelOptionPrice", { input, output }),
              )}
            />
          ))}
        </datalist>
        <small className="field-help">{t("core.accounts.modelNameHint")}</small>
        {trimmedModel.length > 0 && spec === undefined ? (
          <small className="accounts-model__advisory">
            {t("core.accounts.modelUnknown")}
          </small>
        ) : null}
        {familyMismatch && spec !== undefined ? (
          <small className="accounts-model__advisory">
            {t("core.accounts.modelFamilyMismatch", { family: spec.provider })}
          </small>
        ) : null}
      </label>

      <label className="field" htmlFor={effortFieldId}>
        <span className="field-label">{t("core.accounts.modelEffort")}</span>
        <input
          id={effortFieldId}
          className="input"
          type="text"
          value={effort}
          list={effortListId}
          maxLength={32}
          spellCheck={false}
          autoCapitalize="none"
          autoComplete="off"
          disabled={disabled}
          onChange={(event) => onEffortChange(event.target.value)}
        />
        <datalist id={effortListId}>
          {effortSuggestions(provider).map((suggestion) => (
            <option key={suggestion} value={suggestion} />
          ))}
        </datalist>
        <small className="field-help">{t(effortHintKey(provider))}</small>
        <small className="field-help">
          {slot === "primary" || backup
            ? t("core.accounts.modelPrimaryEffortEmpty")
            : t("core.accounts.modelEffortHint")}
        </small>
      </label>

      <div className="accounts-model__test-row">
        <Button
          type="button"
          variant="secondary"
          size="sm"
          onClick={onTest}
          disabled={
            disabled ||
            testing ||
            endpointId.length === 0 ||
            trimmedModel.length === 0 ||
            (effortRequired && effort.trim().length === 0)
          }
        >
          <Icon name="spark" size={13} />
          {visibleTest.status === "testing"
            ? t("core.accounts.modelTesting")
            : t("core.accounts.modelTest")}
        </Button>
        <span
          className={`accounts-model__test-hint${
            needsTest ? " accounts-model__test-hint--required" : ""
          }`}
        >
          {needsTest
            ? t("core.accounts.modelTestRequired")
            : t("core.accounts.modelTestHint")}
        </span>
        <BackupClearButton
          visible={backup && hasValue}
          disabled={disabled}
          onClear={onClear}
        />
      </div>
      <SlotTestLine test={visibleTest} />
    </fieldset>
  );
}

/** Stored warnings and degradation, always advisory and never blocking. */
function AssignmentNotices({
  assignment,
}: {
  readonly assignment: ModelAssignmentSchema;
}) {
  const { t } = useI18n();
  return (
    <>
      {assignment.degraded_reason ? (
        <p className="accounts-model__degraded" role="status">
          <Icon name="info" size={14} />
          {DEGRADED_KEYS[assignment.degraded_reason]
            ? t(DEGRADED_KEYS[assignment.degraded_reason])
            : t("core.accounts.modelDegradedUnknown", {
                reason: assignment.degraded_reason,
              })}
        </p>
      ) : null}
      {assignment.warnings.some(
        (warning) => warning !== "aux_inherited_from_primary",
      ) ? (
        <ul
          className="accounts-model__warnings"
          aria-label={t("core.accounts.modelWarningsTitle")}
        >
          {assignment.warnings
            .filter((warning) => warning !== "aux_inherited_from_primary")
            .map((warning) => (
              <li key={warning}>
                {WARNING_KEYS[warning] ? t(WARNING_KEYS[warning]) : warning}
              </li>
            ))}
        </ul>
      ) : null}
    </>
  );
}

interface BudgetSectionProps {
  readonly idPrefix: string;
  readonly windowText: string;
  readonly thresholdText: string;
  readonly budget: BudgetParse;
  readonly disabled: boolean;
  readonly onWindowChange: (value: string) => void;
  readonly onThresholdChange: (value: string) => void;
}

/** Context-window and compaction-threshold fields for one account. */
function BudgetSection({
  idPrefix,
  windowText,
  thresholdText,
  budget,
  disabled,
  onWindowChange,
  onThresholdChange,
}: BudgetSectionProps) {
  const { t, formatNumber } = useI18n();
  let percent = 0;
  if (
    budget.window !== null &&
    budget.threshold !== null &&
    budget.window > 0
  ) {
    percent = Math.min(
      100,
      Math.round((budget.threshold / budget.window) * 100),
    );
  }
  return (
    <section
      className="accounts-model__budget"
      aria-labelledby={`${idPrefix}-budget-title`}
    >
      <div className="accounts-model__budget-head">
        <h3 id={`${idPrefix}-budget-title`}>
          {t("core.accounts.modelBudgetTitle")}
        </h3>
        <Badge tone={budget.error === null ? "neutral" : "ochre"}>
          {t("core.accounts.modelBudgetPercent", {
            percent: formatNumber(percent),
          })}
        </Badge>
      </div>
      <p className="accounts-model__budget-description">
        {t("core.accounts.modelBudgetDescription")}
      </p>
      <div className="accounts-model__budget-grid">
        <label className="field" htmlFor={`${idPrefix}-window`}>
          <span className="field-label">
            {t("core.accounts.modelContextWindow")}
          </span>
          <input
            id={`${idPrefix}-window`}
            className="input"
            type="number"
            inputMode="numeric"
            min={CONTEXT_WINDOW_MIN}
            max={CONTEXT_WINDOW_MAX}
            step={1000}
            value={windowText}
            disabled={disabled}
            onChange={(event) => onWindowChange(event.target.value)}
          />
          <small className="field-help">
            {t("core.accounts.modelContextWindowHint")}
          </small>
          {budget.error === "range" ? (
            <small className="accounts-model__field-error">
              {t("core.accounts.modelBudgetInvalid")}
            </small>
          ) : null}
        </label>
        <label className="field" htmlFor={`${idPrefix}-threshold`}>
          <span className="field-label">
            {t("core.accounts.modelCompactionThreshold")}
          </span>
          <input
            id={`${idPrefix}-threshold`}
            className={
              budget.error === "order"
                ? "input accounts-model__input--invalid"
                : "input"
            }
            type="number"
            inputMode="numeric"
            min={THRESHOLD_MIN}
            max={THRESHOLD_MAX}
            step={1000}
            value={thresholdText}
            disabled={disabled}
            aria-invalid={budget.error === "order" ? true : undefined}
            onChange={(event) => onThresholdChange(event.target.value)}
          />
          <small className="field-help">
            {t("core.accounts.modelThresholdHint")}
          </small>
          {budget.error === "range" ? (
            <small className="accounts-model__field-error">
              {t("core.accounts.modelBudgetInvalid")}
            </small>
          ) : null}
          {budget.error === "order" ? (
            <small className="accounts-model__field-error">
              {t("core.accounts.modelThresholdOrder")}
            </small>
          ) : null}
        </label>
      </div>
      <p className="accounts-model__budget-hint">
        {t("core.accounts.modelCostHint")}
      </p>
    </section>
  );
}

interface ResetSectionProps {
  readonly name: string;
  readonly submitting: boolean;
  readonly confirming: boolean;
  readonly onRequest: () => void;
  readonly onCancel: () => void;
  readonly onConfirm: () => void;
}

/** Destructive assignment reset with the shared confirm pattern. */
function ResetSection({
  name,
  submitting,
  confirming,
  onRequest,
  onCancel,
  onConfirm,
}: ResetSectionProps) {
  const { t } = useI18n();
  return (
    <section
      className="accounts-model__danger"
      aria-label={t("core.accounts.modelResetTitle")}
    >
      <div className="accounts-model__danger-copy">
        <strong>{t("core.accounts.modelResetTitle")}</strong>
        <small>{t("core.accounts.modelResetDescription")}</small>
      </div>
      {confirming ? (
        <div className="accounts-model__confirm" role="alert">
          <p>
            <Icon name="info" size={15} />
            {t("core.accounts.modelResetConfirm", { name })}
          </p>
          <div className="accounts-model__confirm-actions">
            <Button
              type="button"
              variant="danger"
              size="sm"
              onClick={onConfirm}
              disabled={submitting}
            >
              {submitting
                ? t("core.accounts.modelResetting")
                : t("core.accounts.modelResetConfirmAction")}
            </Button>
            <Button
              type="button"
              variant="ghost"
              size="sm"
              onClick={onCancel}
              disabled={submitting}
            >
              {t("core.accounts.modelResetCancel")}
            </Button>
          </div>
        </div>
      ) : (
        <Button
          type="button"
          variant="danger"
          size="sm"
          onClick={onRequest}
          disabled={submitting}
        >
          {t("core.accounts.modelReset")}
        </Button>
      )}
    </section>
  );
}

interface SaveBlockReason {
  readonly key: TranslationKey;
  readonly params?: Record<string, string>;
}

interface DialogFeedbackProps {
  readonly localError: string | null;
  readonly error: string | null;
  readonly blockReason: SaveBlockReason | null;
}

/** Local validation, server rejection, or the specific save blocker. */
function DialogFeedback({
  localError,
  error,
  blockReason,
}: DialogFeedbackProps) {
  const { t } = useI18n();
  if (localError || error) {
    return (
      <p className="accounts-form__error" role="alert">
        <Icon name="info" size={15} />
        {localError ?? error}
      </p>
    );
  }
  if (blockReason) {
    return (
      <p className="accounts-model__save-note" role="status">
        <Icon name="info" size={14} />
        {t(blockReason.key, blockReason.params)}
      </p>
    );
  }
  return null;
}

interface ModelDialogProps {
  readonly account: AccountSchema;
  readonly assignment: ModelAssignmentSchema;
  readonly onClose: () => void;
  readonly onSave: (payload: ModelAssignmentUpdateSchema) => void;
  readonly onReset: () => void;
  readonly submitting: boolean;
  readonly error: string | null;
  readonly inline?: boolean;
}

/**
 * Root editor for one account's two model endpoints and their optional backups.
 *
 * Save stays disabled until every changed slot (and every set, changed backup)
 * has a successful probe for its
 * current endpoint/model/effort fingerprint. Budget-only edits need no probe,
 * because the fingerprint excludes the context window and threshold. The
 * server re-probes changed slots by its own fingerprint, so this check is UX
 * only and never the enforcement.
 */
export function ModelDialog({
  account,
  assignment,
  onClose,
  onSave,
  onReset,
  submitting,
  error,
  inline = false,
}: ModelDialogProps) {
  const { t } = useI18n();
  const apiErrorMessage = useApiErrorMessage();
  const idPrefix = useId();
  const initial = createInitialForm(assignment);

  const [primaryEndpointId, setPrimaryEndpointId] = useState(
    initial.primaryEndpointId,
  );
  const [primaryModel, setPrimaryModel] = useState(initial.primaryModel);
  const [primaryEffort, setPrimaryEffort] = useState(initial.primaryEffort);
  const [auxEndpointId, setAuxEndpointId] = useState(initial.auxEndpointId);
  const [auxModel, setAuxModel] = useState(initial.auxModel);
  const [auxEffort, setAuxEffort] = useState(initial.auxEffort);
  const [windowText, setWindowText] = useState(initial.windowText);
  const [thresholdText, setThresholdText] = useState(initial.thresholdText);
  const [primaryTest, setPrimaryTest] = useState<SlotTestState>(IDLE_TEST);
  const [auxTest, setAuxTest] = useState<SlotTestState>(IDLE_TEST);
  const [primaryBackup, setPrimaryBackup] = useState<BackupFields>(
    initial.primaryBackup,
  );
  const [auxBackup, setAuxBackup] = useState<BackupFields>(initial.auxBackup);
  const [primaryBackupTest, setPrimaryBackupTest] =
    useState<SlotTestState>(IDLE_TEST);
  const [auxBackupTest, setAuxBackupTest] = useState<SlotTestState>(IDLE_TEST);
  const [localError, setLocalError] = useState<string | null>(null);
  const [confirmingReset, setConfirmingReset] = useState(false);

  const endpointsQuery = useListChatEndpoints({
    query: { retry: false, staleTime: 60_000 },
  });
  const catalogQuery = useListChatModels({
    query: { retry: false, staleTime: 300_000 },
  });
  const probe = useProbeChatEndpoint();

  const endpoints = (endpointsQuery.data?.items ?? []).filter(
    (item) =>
      item.is_active && item.provider !== "none" && item.configured,
  );
  const catalog = catalogQuery.data?.items ?? [];
  const name = account.display_name ?? account.username;
  const budget = parseBudget(windowText, thresholdText);

  // A legacy account with no assignment opens with both slots empty. Derive
  // the deployment's first usable endpoint as a fallback value instead of
  // writing state during render; the first edit or test promotes it into the
  // controlled fields.
  const fallbackEndpoint =
    assignment.chat_provider_config_id === null ? endpoints[0] : undefined;
  const fallbackEndpointId = fallbackEndpoint
    ? String(fallbackEndpoint.id)
    : "";
  const fallbackModel = fallbackEndpoint?.model ?? "";
  const primaryEndpointValue = primaryEndpointId || fallbackEndpointId;
  const primaryModelValue = primaryModel || fallbackModel;
  const auxEndpointValue = auxEndpointId || fallbackEndpointId;
  const auxModelValue = auxModel || fallbackModel;

  const primaryFingerprint = fingerprint(
    primaryEndpointValue,
    primaryModelValue,
    primaryEffort,
  );
  const auxFingerprint = fingerprint(
    auxEndpointValue,
    auxModelValue,
    auxEffort,
  );
  const primaryChanged =
    primaryFingerprint !== initial.initialPrimaryFingerprint;
  const auxChanged = auxFingerprint !== initial.initialAuxFingerprint;
  const primaryTested =
    !primaryChanged ||
    (primaryTest.status === "ok" &&
      primaryTest.fingerprint === primaryFingerprint);
  const auxTested =
    !auxChanged ||
    (auxTest.status === "ok" && auxTest.fingerprint === auxFingerprint);
  const endpointsReady = !endpointsQuery.isPending && !endpointsQuery.isError;
  const primaryComplete =
    primaryEndpointValue.length > 0 && primaryModelValue.trim().length > 0;
  const auxComplete =
    auxEndpointValue.length > 0 &&
    auxModelValue.trim().length > 0;
  // A cleared backup needs no test; a set, changed one needs a passing test
  // for its current fingerprint.
  const backupNeedsTestFor = (
    fields: BackupFields,
    initialFingerprint: string,
    test: SlotTestState,
  ): boolean => {
    const current = backupFingerprint(fields);
    if (current === "" || current === initialFingerprint) {
      return false;
    }
    return !(test.status === "ok" && test.fingerprint === current);
  };
  const primaryBackupNeedsTest = backupNeedsTestFor(
    primaryBackup,
    initial.initialPrimaryBackupFingerprint,
    primaryBackupTest,
  );
  const auxBackupNeedsTest = backupNeedsTestFor(
    auxBackup,
    initial.initialAuxBackupFingerprint,
    auxBackupTest,
  );
  const anyBackupIncomplete =
    backupIncomplete(primaryBackup) || backupIncomplete(auxBackup);
  const anyBackupNeedsTest =
    !anyBackupIncomplete && (primaryBackupNeedsTest || auxBackupNeedsTest);
  const saveAllowed = canSave({
    submitting,
    probing: probe.isPending,
    endpointsReady,
    primaryComplete,
    auxComplete,
    budgetError: budget.error,
    primaryChanged,
    primaryTested,
    auxChanged,
    auxTested,
    backupIncomplete: anyBackupIncomplete,
    backupNeedsTest: anyBackupNeedsTest,
  });
  const primaryNeedsTest = primaryChanged && !primaryTested;
  const auxNeedsTest = auxChanged && !auxTested;
  const saveBlock = resolveSaveBlock({
    endpointsReady,
    primaryComplete,
    auxComplete,
    budgetError: budget.error,
    primaryNeedsTest,
    auxNeedsTest,
    backupIncomplete: anyBackupIncomplete,
    backupNeedsTest: anyBackupNeedsTest,
    probing: probe.isPending,
  });
  const saveReasonId = `${idPrefix}-save-reason`;

  const setConnectionTest = (connection: Connection, next: SlotTestState) => {
    if (connection === "primary") {
      setPrimaryTest(next);
    } else if (connection === "auxiliary") {
      setAuxTest(next);
    } else if (connection === "primaryBackup") {
      setPrimaryBackupTest(next);
    } else {
      setAuxBackupTest(next);
    }
  };

  const connectionValues = (connection: Connection): BackupFields => {
    if (connection === "primary") {
      return {
        endpointId: primaryEndpointValue,
        model: primaryModelValue,
        effort: primaryEffort,
      };
    }
    if (connection === "auxiliary") {
      return {
        endpointId: auxEndpointValue,
        model: auxModelValue,
        effort: auxEffort,
      };
    }
    return connection === "primaryBackup" ? primaryBackup : auxBackup;
  };

  const runTest = async (connection: Connection) => {
    const { endpointId, model, effort } = connectionValues(connection);
    const purpose: Slot =
      connection === "primary" || connection === "primaryBackup"
        ? "primary"
        : "auxiliary";
    const slotFingerprint = fingerprint(endpointId, model, effort);
    setLocalError(null);
    setConnectionTest(connection, {
      status: "testing",
      fingerprint: slotFingerprint,
      latencyMs: null,
      resolvedModel: null,
      detail: null,
    });
    try {
      const result = await probe.mutateAsync({
        providerConfigId: Number(endpointId),
        data: {
          model: model.trim(),
          reasoning_effort: effort.trim().length > 0 ? effort.trim() : null,
          purpose,
        },
      });
      setConnectionTest(connection, {
        status: result.ok ? "ok" : "error",
        fingerprint: slotFingerprint,
        latencyMs: result.latency_ms,
        resolvedModel: result.resolved_model,
        detail: result.detail,
      });
    } catch (caught) {
      setConnectionTest(connection, {
        status: "error",
        fingerprint: slotFingerprint,
        latencyMs: null,
        resolvedModel: null,
        detail: apiErrorMessage(caught, "core.accounts.modelTestError"),
      });
    }
  };

  const submit = () => {
    setLocalError(null);
    const built = buildPayload({
      primaryEndpointId: primaryEndpointValue,
      primaryModel: primaryModelValue,
      primaryEffort,
      auxEndpointId: auxEndpointValue,
      auxModel: auxModelValue,
      auxEffort,
      primaryBackup,
      auxBackup,
      budget,
    });
    if (built.payload === null || built.errorKey !== null) {
      setLocalError(
        built.errorKey === null ? null : t(built.errorKey),
      );
      return;
    }
    if (!saveAllowed) {
      return;
    }
    onSave(built.payload);
  };

  return (
    <AccountDialog
      eyebrow={t("core.accounts.eyebrow")}
      title={t("core.accounts.modelDialogTitle")}
      description={t("core.accounts.modelDialogDescription", { name })}
      onClose={onClose}
      busy={submitting}
      size="md"
      inline={inline}
      actions={
        <>
          {saveBlock ? (
            <span
              id={saveReasonId}
              className="accounts-model__save-reason"
              role="status"
            >
              <Icon name="info" size={14} />
              {t(saveBlock.key, saveBlock.params)}
            </span>
          ) : null}
          <Button
            type="button"
            variant="ghost"
            onClick={onClose}
            disabled={submitting}
          >
            {t("core.accounts.modelClose")}
          </Button>
          <Button
            type="button"
            variant="ink"
            onClick={submit}
            disabled={!saveAllowed}
            aria-describedby={saveBlock ? saveReasonId : undefined}
            title={saveBlock ? t(saveBlock.key, saveBlock.params) : undefined}
          >
            {submitting
              ? t("core.accounts.modelSaving")
              : t("core.accounts.modelSave")}
          </Button>
        </>
      }
    >
      <p className="accounts-model__hint">
        {t("core.accounts.modelDialogHelp")}
      </p>

      <AssignmentNotices assignment={assignment} />

      {endpointsQuery.isError ? (
        <p className="accounts-form__error" role="alert">
          <Icon name="info" size={15} />
          {t("core.accounts.modelEndpointError")}
        </p>
      ) : null}
      {!endpointsQuery.isPending &&
      !endpointsQuery.isError &&
      endpoints.length === 0 ? (
        <p className="accounts-model__advisory">
          {t("core.accounts.modelEndpointEmpty")}
        </p>
      ) : null}

      <div className="accounts-model__slots">
        <SlotFields
          idPrefix={idPrefix}
          slot="primary"
          endpoints={endpoints}
          catalog={catalog}
          endpointId={primaryEndpointValue}
          model={primaryModelValue}
          effort={primaryEffort}
          endpointLabelOverride={assignment.chat_provider_label}
          test={primaryTest}
          disabled={submitting}
          testing={probe.isPending}
          effortRequired={false}
          needsTest={primaryNeedsTest}
          onEndpointChange={(value) => {
            setPrimaryEndpointId(value);
            setLocalError(null);
          }}
          onModelChange={(value) => {
            setPrimaryModel(value);
            setLocalError(null);
          }}
          onEffortChange={(value) => {
            setPrimaryEffort(value);
            setLocalError(null);
          }}
          onTest={() => void runTest("primary")}
        />

        <SlotFields
          idPrefix={idPrefix}
          slot="primary"
          backup
          endpoints={endpoints}
          catalog={catalog}
          endpointId={primaryBackup.endpointId}
          model={primaryBackup.model}
          effort={primaryBackup.effort}
          endpointLabelOverride={assignment.chat_backup_provider_label}
          test={primaryBackupTest}
          disabled={submitting}
          testing={probe.isPending}
          effortRequired={false}
          needsTest={primaryBackupNeedsTest}
          onEndpointChange={(value) => {
            setPrimaryBackup((current) => ({ ...current, endpointId: value }));
            setLocalError(null);
          }}
          onModelChange={(value) => {
            setPrimaryBackup((current) => ({ ...current, model: value }));
            setLocalError(null);
          }}
          onEffortChange={(value) => {
            setPrimaryBackup((current) => ({ ...current, effort: value }));
            setLocalError(null);
          }}
          onTest={() => void runTest("primaryBackup")}
          onClear={() => {
            setPrimaryBackup(EMPTY_BACKUP);
            setLocalError(null);
          }}
        />

        <SlotFields
          idPrefix={idPrefix}
          slot="auxiliary"
          endpoints={endpoints}
          catalog={catalog}
          endpointId={auxEndpointValue}
          model={auxModelValue}
          effort={auxEffort}
          endpointLabelOverride={
            initial.inheritedAux
              ? assignment.chat_provider_label
              : assignment.aux_provider_label
          }
          test={auxTest}
          disabled={submitting}
          testing={probe.isPending}
          effortRequired={false}
          needsTest={auxNeedsTest}
          onEndpointChange={(value) => {
            setAuxEndpointId(value);
            setLocalError(null);
          }}
          onModelChange={(value) => {
            setAuxModel(value);
            setLocalError(null);
          }}
          onEffortChange={(value) => {
            setAuxEffort(value);
            setLocalError(null);
          }}
          onTest={() => void runTest("auxiliary")}
        />

        <SlotFields
          idPrefix={idPrefix}
          slot="auxiliary"
          backup
          endpoints={endpoints}
          catalog={catalog}
          endpointId={auxBackup.endpointId}
          model={auxBackup.model}
          effort={auxBackup.effort}
          endpointLabelOverride={assignment.aux_backup_provider_label}
          test={auxBackupTest}
          disabled={submitting}
          testing={probe.isPending}
          effortRequired={false}
          needsTest={auxBackupNeedsTest}
          onEndpointChange={(value) => {
            setAuxBackup((current) => ({ ...current, endpointId: value }));
            setLocalError(null);
          }}
          onModelChange={(value) => {
            setAuxBackup((current) => ({ ...current, model: value }));
            setLocalError(null);
          }}
          onEffortChange={(value) => {
            setAuxBackup((current) => ({ ...current, effort: value }));
            setLocalError(null);
          }}
          onTest={() => void runTest("auxiliaryBackup")}
          onClear={() => {
            setAuxBackup(EMPTY_BACKUP);
            setLocalError(null);
          }}
        />
      </div>

      {initial.inheritedAux ? (
        <p className="accounts-model__advisory">
          {t("core.accounts.modelAuxInherited")}
        </p>
      ) : null}
      {initial.inheritedAuxBackup ? (
        <p className="accounts-model__advisory">
          {t("core.accounts.modelBackupAuxInherited")}
        </p>
      ) : null}

      <BudgetSection
        idPrefix={idPrefix}
        windowText={windowText}
        thresholdText={thresholdText}
        budget={budget}
        disabled={submitting}
        onWindowChange={(value) => {
          setWindowText(value);
          setLocalError(null);
        }}
        onThresholdChange={(value) => {
          setThresholdText(value);
          setLocalError(null);
        }}
      />

      <ResetSection
        name={name}
        submitting={submitting}
        confirming={confirmingReset}
        onRequest={() => setConfirmingReset(true)}
        onCancel={() => setConfirmingReset(false)}
        onConfirm={() => {
          setConfirmingReset(false);
          onReset();
        }}
      />

      <DialogFeedback
        localError={localError}
        error={error}
        blockReason={saveBlock}
      />
    </AccountDialog>
  );
}
