import { useId, useState } from "react";

import { effortSuggestions } from "../../../lib/reasoning-effort";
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
import {
  connectionFingerprint,
  connectionPayload,
  effectiveConnection,
  prefillFromEndpoint,
  storedUsesDefaults,
  type ConnectionFields,
  type EffectiveConnection,
} from "./model-defaults";
import "../accounts.css";

type Slot = "primary" | "auxiliary";
type Connection = Slot | "primaryBackup" | "auxiliaryBackup";
type Connections = Readonly<Record<Connection, ConnectionFields>>;

const CONNECTIONS: readonly Connection[] = [
  "primary",
  "primaryBackup",
  "auxiliary",
  "auxiliaryBackup",
];

/** The initial fingerprint of a connection that inherits another slot. */
const INHERITED_FINGERPRINT = "inherited";

const CONTEXT_WINDOW_MIN = 8_000;
const CONTEXT_WINDOW_MAX = 2_000_000;
const THRESHOLD_MIN = 1_000;
const THRESHOLD_MAX = 1_000_000;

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
  readonly inheritedAuxBackup: boolean;
  readonly connections: Connections;
  readonly fingerprints: Readonly<Record<Connection, string>>;
  readonly windowText: string;
  readonly thresholdText: string;
}

const EMPTY_CONNECTION: ConnectionFields = {
  endpointId: "",
  model: "",
  effort: "",
  useDefaults: true,
};

function storedConnection(
  endpointId: string,
  effectiveModel: string | null,
  effectiveEffort: string | null,
  useDefaults: boolean,
): ConnectionFields {
  return {
    endpointId,
    model: effectiveModel ?? "",
    effort: effectiveEffort ?? "",
    // An empty connection starts in defaults mode so picking an endpoint
    // immediately shows (and uses) that endpoint's model and effort.
    useDefaults: endpointId.length === 0 || useDefaults,
  };
}

function storedFingerprint(fields: ConnectionFields): string {
  return connectionFingerprint(fields.endpointId, {
    model: fields.model.trim(),
    effort: fields.effort.trim(),
  });
}

function createInitialForm(assignment: ModelAssignmentSchema): InitialForm {
  const inheritedAux = assignment.warnings.includes(
    "aux_inherited_from_primary",
  );
  const primary = storedConnection(
    numericText(assignment.chat_provider_config_id),
    assignment.effective_chat_model,
    assignment.effective_chat_effort,
    storedUsesDefaults(assignment.chat_model, assignment.chat_reasoning_effort),
  );
  const auxiliary = storedConnection(
    inheritedAux
      ? primary.endpointId
      : numericText(assignment.aux_provider_config_id),
    assignment.effective_aux_model,
    assignment.effective_aux_effort,
    inheritedAux
      ? storedUsesDefaults(
          assignment.chat_model,
          assignment.aux_reasoning_effort,
        )
      : storedUsesDefaults(assignment.aux_model, assignment.aux_reasoning_effort),
  );
  const primaryBackup = storedConnection(
    numericText(assignment.chat_backup_provider_config_id),
    assignment.effective_chat_backup_model,
    assignment.effective_chat_backup_effort,
    storedUsesDefaults(
      assignment.chat_backup_model,
      assignment.chat_backup_reasoning_effort,
    ),
  );
  // While the auxiliary slot inherits the primary, the auxiliary backup may
  // inherit the primary backup too: the server reports it only as effective
  // values, so the endpoint comes from the primary backup row.
  const inheritedAuxBackup =
    assignment.aux_backup_provider_config_id === null &&
    assignment.aux_backup_model === null &&
    assignment.effective_aux_backup_model !== null;
  const auxiliaryBackup = storedConnection(
    inheritedAuxBackup
      ? primaryBackup.endpointId
      : numericText(assignment.aux_backup_provider_config_id),
    assignment.effective_aux_backup_model,
    assignment.effective_aux_backup_effort,
    inheritedAuxBackup
      ? storedUsesDefaults(
          assignment.chat_backup_model,
          assignment.aux_backup_reasoning_effort,
        )
      : storedUsesDefaults(
          assignment.aux_backup_model,
          assignment.aux_backup_reasoning_effort,
        ),
  );
  return {
    inheritedAux,
    inheritedAuxBackup,
    connections: {
      primary,
      auxiliary,
      primaryBackup,
      auxiliaryBackup,
    },
    fingerprints: {
      primary: storedFingerprint(primary),
      // An inherited pair has no stored connection fingerprint, so the server
      // probes it on the first save that makes it explicit. Match that: the
      // prefilled connection counts as changed until it is tested.
      auxiliary: inheritedAux ? INHERITED_FINGERPRINT : storedFingerprint(auxiliary),
      primaryBackup: storedFingerprint(primaryBackup),
      auxiliaryBackup: inheritedAuxBackup
        ? INHERITED_FINGERPRINT
        : storedFingerprint(auxiliaryBackup),
    },
    windowText: numericText(assignment.effective_context_window_tokens),
    thresholdText: numericText(
      assignment.effective_compaction_threshold_tokens,
    ),
  };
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

function numericText(value: number | null): string {
  return value === null ? "" : String(value);
}


function endpointLabel(endpoint: ChatEndpointSchema): string {
  return [endpoint.label, endpoint.provider, endpoint.base_url_host]
    .filter((part): part is string => Boolean(part))
    .join(" · ");
}

function effortHintKey(provider: string): TranslationKey {
  return EFFORT_HINT_KEYS[provider] ?? "core.accounts.modelEffortHintsOther";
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

interface BuildPayloadResult {
  readonly payload: ModelAssignmentUpdateSchema | null;
  readonly errorKey: TranslationKey | null;
}

/** The stored backup fields; an empty endpoint clears the backup. */
function backupPayload(fields: ConnectionFields): {
  readonly id: number | null;
  readonly model: string | null;
  readonly effort: string | null;
} {
  if (fields.endpointId.length === 0) {
    return { id: null, model: null, effort: null };
  }
  const { model, effort } = connectionPayload(fields);
  return { id: Number(fields.endpointId), model, effort };
}

function buildPayload(
  connections: Connections,
  budget: BudgetParse,
): BuildPayloadResult {
  if (budget.error === "range") {
    return { payload: null, errorKey: "core.accounts.modelBudgetInvalid" };
  }
  if (budget.error === "order") {
    return { payload: null, errorKey: "core.accounts.modelThresholdOrder" };
  }
  const primary = connectionPayload(connections.primary);
  const auxiliary = connectionPayload(connections.auxiliary);
  const primaryBackup = backupPayload(connections.primaryBackup);
  const auxiliaryBackup = backupPayload(connections.auxiliaryBackup);
  return {
    payload: {
      chat_provider_config_id: Number(connections.primary.endpointId),
      chat_model: primary.model,
      chat_reasoning_effort: primary.effort,
      aux_provider_config_id: Number(connections.auxiliary.endpointId),
      aux_model: auxiliary.model,
      aux_reasoning_effort: auxiliary.effort,
      context_window_tokens: budget.window,
      compaction_threshold_tokens: budget.threshold,
      chat_backup_provider_config_id: primaryBackup.id,
      chat_backup_model: primaryBackup.model,
      chat_backup_reasoning_effort: primaryBackup.effort,
      aux_backup_provider_config_id: auxiliaryBackup.id,
      aux_backup_model: auxiliaryBackup.model,
      aux_backup_reasoning_effort: auxiliaryBackup.effort,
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

/** The "use the endpoint's defaults" switch; hidden without an endpoint. */
function EndpointDefaultsToggle({
  id,
  visible,
  checked,
  disabled,
  onChange,
}: {
  readonly id: string;
  readonly visible: boolean;
  readonly checked: boolean;
  readonly disabled: boolean;
  readonly onChange: (value: boolean) => void;
}) {
  const { t } = useI18n();
  if (!visible) {
    return null;
  }
  return (
    <label className="accounts-model__defaults" htmlFor={id}>
      <input
        id={id}
        type="checkbox"
        checked={checked}
        disabled={disabled}
        onChange={(event) => onChange(event.target.checked)}
      />
      <span>{t("core.accounts.modelUseEndpointDefaults")}</span>
    </label>
  );
}

/** The endpoint's model-version note, shown under the endpoint picker. */
function EndpointVersionNote({ version }: { readonly version: string | null }) {
  const { t } = useI18n();
  if (!version) {
    return null;
  }
  return (
    <small className="field-help">
      {t("core.accounts.modelEndpointVersion", { version })}
    </small>
  );
}

interface SlotFieldsProps {
  readonly idPrefix: string;
  readonly slot: Slot;
  readonly endpoints: readonly ChatEndpointSchema[];
  readonly catalog: readonly ModelCatalogEntrySchema[];
  readonly fields: ConnectionFields;
  readonly effective: EffectiveConnection;
  readonly endpointLabelOverride: string | null;
  readonly test: SlotTestState;
  readonly disabled: boolean;
  readonly testing: boolean;
  readonly needsTest: boolean;
  readonly onEndpointChange: (value: string) => void;
  readonly onModelChange: (value: string) => void;
  readonly onEffortChange: (value: string) => void;
  readonly onUseDefaultsChange: (value: boolean) => void;
  readonly onTest: () => void;
  /** Render the optional backup connection of ``slot`` instead of the slot. */
  readonly backup?: boolean;
  readonly onClear?: () => void;
}

/**
 * One endpoint/model/effort connection. While "use the endpoint's defaults"
 * is on, the model and effort fields show the endpoint's values read-only and
 * the account follows later endpoint changes. Off, both fields are free text,
 * pre-filled from the endpoint; the datalists are suggestions only.
 */
function SlotFields({
  idPrefix,
  slot,
  endpoints,
  catalog,
  fields,
  effective,
  endpointLabelOverride,
  test,
  disabled,
  testing,
  needsTest,
  onEndpointChange,
  onModelChange,
  onEffortChange,
  onUseDefaultsChange,
  onTest,
  backup = false,
  onClear,
}: SlotFieldsProps) {
  const { t } = useI18n();
  const { endpointId, useDefaults } = fields;
  const endpoint = endpoints.find((item) => String(item.id) === endpointId);
  const provider = endpoint?.provider ?? "";
  const spec = catalog.find((entry) => entry.model === effective.model);
  const currentFingerprint = connectionFingerprint(endpointId, effective);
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
  const defaultsFieldId = `${idPrefix}-${fieldKey}-defaults`;
  const modelFieldId = `${idPrefix}-${fieldKey}-model`;
  const effortFieldId = `${idPrefix}-${fieldKey}-effort`;
  const modelListId = `${idPrefix}-${fieldKey}-models`;
  const effortListId = `${idPrefix}-${fieldKey}-efforts`;
  const { title, description } = slotHeading(slot, backup, t);
  const hasEndpoint = endpointId.length > 0;
  const unavailableLabel = endpointLabelOverride ?? endpointId;
  const modelValue = useDefaults ? effective.model : fields.model;
  const effortValue = useDefaults ? effective.effort : fields.effort;
  const fieldsLocked = disabled || (useDefaults && hasEndpoint);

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
          {hasEndpoint && endpoint === undefined ? (
            <option value={endpointId}>
              {t("core.accounts.modelEndpointUnavailable", {
                label: unavailableLabel,
              })}
            </option>
          ) : null}
        </select>
        <EndpointVersionNote version={endpoint?.model_version ?? null} />
      </label>

      <EndpointDefaultsToggle
        id={defaultsFieldId}
        visible={hasEndpoint}
        checked={useDefaults}
        disabled={disabled}
        onChange={onUseDefaultsChange}
      />

      <label className="field" htmlFor={modelFieldId}>
        <span className="field-label">{t("core.accounts.modelName")}</span>
        <input
          id={modelFieldId}
          className="input"
          type="text"
          value={modelValue}
          list={modelListId}
          maxLength={128}
          spellCheck={false}
          autoCapitalize="none"
          autoComplete="off"
          placeholder={endpoint?.model ?? undefined}
          disabled={fieldsLocked}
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
        <small className="field-help">
          {fieldsLocked && !disabled
            ? t("core.accounts.modelDefaultsHint")
            : t("core.accounts.modelNameHint")}
        </small>
        {effective.model.length > 0 && spec === undefined ? (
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
          value={effortValue}
          list={effortListId}
          maxLength={32}
          spellCheck={false}
          autoCapitalize="none"
          autoComplete="off"
          placeholder={
            fieldsLocked ? t("core.accounts.modelEffortOmitted") : undefined
          }
          disabled={fieldsLocked}
          onChange={(event) => onEffortChange(event.target.value)}
        />
        <datalist id={effortListId}>
          {effortSuggestions(provider).map((suggestion) => (
            <option key={suggestion} value={suggestion} />
          ))}
        </datalist>
        <small className="field-help">{t(effortHintKey(provider))}</small>
        <small className="field-help">
          {t("core.accounts.modelPrimaryEffortEmpty")}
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
            !hasEndpoint ||
            effective.model.length === 0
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
          visible={backup && hasEndpoint}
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
 * Each connection either follows its AI endpoint's defaults (model and
 * effort stored as NULL, resolved at call time) or overrides them; choosing an
 * endpoint pre-fills the endpoint's values. Save stays disabled until every
 * changed connection has a successful probe for its current effective
 * endpoint/model/effort. Budget-only edits need no probe, because the
 * fingerprint excludes the context window and threshold. The server re-probes
 * changed connections by its own fingerprint, so this check is UX only and
 * never the enforcement.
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

  const [connections, setConnections] = useState<Connections>(
    initial.connections,
  );
  const [tests, setTests] = useState<Readonly<Record<Connection, SlotTestState>>>(
    {
      primary: IDLE_TEST,
      auxiliary: IDLE_TEST,
      primaryBackup: IDLE_TEST,
      auxiliaryBackup: IDLE_TEST,
    },
  );
  const [windowText, setWindowText] = useState(initial.windowText);
  const [thresholdText, setThresholdText] = useState(initial.thresholdText);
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
  const allEndpoints = endpointsQuery.data?.items ?? [];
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

  /** The connection as shown, with the fallback endpoint for the two slots. */
  const fieldsOf = (connection: Connection): ConnectionFields => {
    const fields = connections[connection];
    if (
      fields.endpointId.length > 0 ||
      connection === "primaryBackup" ||
      connection === "auxiliaryBackup"
    ) {
      return fields;
    }
    return { ...fields, endpointId: fallbackEndpointId };
  };
  const endpointOf = (endpointId: string): ChatEndpointSchema | undefined =>
    allEndpoints.find((item) => String(item.id) === endpointId);
  const effectiveOf = (connection: Connection): EffectiveConnection => {
    const fields = fieldsOf(connection);
    return effectiveConnection(fields, endpointOf(fields.endpointId));
  };
  const fingerprintOf = (connection: Connection): string =>
    connectionFingerprint(fieldsOf(connection).endpointId, effectiveOf(connection));

  const changed = (connection: Connection): boolean =>
    fingerprintOf(connection) !== initial.fingerprints[connection];
  const tested = (connection: Connection): boolean => {
    const test = tests[connection];
    return test.status === "ok" && test.fingerprint === fingerprintOf(connection);
  };
  const needsTest = (connection: Connection): boolean =>
    fingerprintOf(connection) !== "" && changed(connection) && !tested(connection);
  const complete = (connection: Connection): boolean =>
    fieldsOf(connection).endpointId.length > 0 &&
    effectiveOf(connection).model.length > 0;
  const backupIncomplete = (connection: Connection): boolean =>
    fieldsOf(connection).endpointId.length > 0 && !complete(connection);

  const endpointsReady = !endpointsQuery.isPending && !endpointsQuery.isError;
  const primaryComplete = complete("primary");
  const auxComplete = complete("auxiliary");
  const primaryChanged = changed("primary");
  const auxChanged = changed("auxiliary");
  const primaryNeedsTest = needsTest("primary");
  const auxNeedsTest = needsTest("auxiliary");
  const anyBackupIncomplete =
    backupIncomplete("primaryBackup") || backupIncomplete("auxiliaryBackup");
  const anyBackupNeedsTest =
    !anyBackupIncomplete &&
    (needsTest("primaryBackup") || needsTest("auxiliaryBackup"));
  const saveAllowed = canSave({
    submitting,
    probing: probe.isPending,
    endpointsReady,
    primaryComplete,
    auxComplete,
    budgetError: budget.error,
    primaryChanged,
    primaryTested: !primaryNeedsTest,
    auxChanged,
    auxTested: !auxNeedsTest,
    backupIncomplete: anyBackupIncomplete,
    backupNeedsTest: anyBackupNeedsTest,
  });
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

  const updateConnection = (
    connection: Connection,
    update: (current: ConnectionFields) => ConnectionFields,
  ) => {
    setLocalError(null);
    setConnections((current) => ({
      ...current,
      [connection]: update(
        // Promote the derived fallback endpoint into state on the first edit.
        current[connection].endpointId.length > 0
          ? current[connection]
          : { ...current[connection], endpointId: fieldsOf(connection).endpointId },
      ),
    }));
  };

  const changeEndpoint = (connection: Connection, endpointId: string) => {
    updateConnection(connection, (current) => {
      if (endpointId.length === 0) {
        return { ...EMPTY_CONNECTION };
      }
      const next = { ...current, endpointId };
      // Picking an endpoint pre-fills its model and effort. In defaults mode
      // the fields already show the endpoint's values.
      return current.useDefaults
        ? next
        : prefillFromEndpoint(next, endpointOf(endpointId));
    });
  };

  const changeUseDefaults = (connection: Connection, useDefaults: boolean) => {
    updateConnection(connection, (current) =>
      useDefaults
        ? { ...current, useDefaults: true }
        : {
            ...prefillFromEndpoint(current, endpointOf(current.endpointId)),
            useDefaults: false,
          },
    );
  };

  const setConnectionTest = (connection: Connection, next: SlotTestState) => {
    setTests((current) => ({ ...current, [connection]: next }));
  };

  const runTest = async (connection: Connection) => {
    const { endpointId } = fieldsOf(connection);
    const { model, effort } = effectiveOf(connection);
    const purpose: Slot =
      connection === "primary" || connection === "primaryBackup"
        ? "primary"
        : "auxiliary";
    const slotFingerprint = fingerprintOf(connection);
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
          model,
          reasoning_effort: effort.length > 0 ? effort : null,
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
    const shown: Connections = {
      primary: fieldsOf("primary"),
      auxiliary: fieldsOf("auxiliary"),
      primaryBackup: fieldsOf("primaryBackup"),
      auxiliaryBackup: fieldsOf("auxiliaryBackup"),
    };
    const built = buildPayload(shown, budget);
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

  const labelOverride = (connection: Connection): string | null => {
    if (connection === "primary") {
      return assignment.chat_provider_label;
    }
    if (connection === "auxiliary") {
      return initial.inheritedAux
        ? assignment.chat_provider_label
        : assignment.aux_provider_label;
    }
    if (connection === "primaryBackup") {
      return assignment.chat_backup_provider_label;
    }
    return assignment.aux_backup_provider_label;
  };

  const renderConnection = (connection: Connection) => {
    const backup =
      connection === "primaryBackup" || connection === "auxiliaryBackup";
    const slot: Slot =
      connection === "primary" || connection === "primaryBackup"
        ? "primary"
        : "auxiliary";
    return (
      <SlotFields
        key={connection}
        idPrefix={idPrefix}
        slot={slot}
        backup={backup}
        endpoints={endpoints}
        catalog={catalog}
        fields={fieldsOf(connection)}
        effective={effectiveOf(connection)}
        endpointLabelOverride={labelOverride(connection)}
        test={tests[connection]}
        disabled={submitting}
        testing={probe.isPending}
        needsTest={needsTest(connection)}
        onEndpointChange={(value) => changeEndpoint(connection, value)}
        onModelChange={(value) =>
          updateConnection(connection, (current) => ({ ...current, model: value }))
        }
        onEffortChange={(value) =>
          updateConnection(connection, (current) => ({
            ...current,
            effort: value,
          }))
        }
        onUseDefaultsChange={(value) => changeUseDefaults(connection, value)}
        onTest={() => void runTest(connection)}
        onClear={
          backup
            ? () => {
                setLocalError(null);
                setConnections((current) => ({
                  ...current,
                  [connection]: { ...EMPTY_CONNECTION },
                }));
              }
            : undefined
        }
      />
    );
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
        {CONNECTIONS.map(renderConnection)}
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
