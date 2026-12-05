import { useId, useState } from "react";

import { Badge } from "../../component/Badge";
import { Button } from "../../component/Button";
import { Icon } from "../../component/Icon";
import { useListChatEndpoints } from "../../generated-apis-types";
import type {
  AccountSchema,
  ChatEndpointSchema,
  ModelAssignmentSchema,
  ModelAssignmentUpdateSchema,
} from "../../generated-apis-types/schemas";
import { useI18n, type TranslationKey } from "../../i18n";
import { AccountDialog } from "./AccountDialog";
import "../accounts.css";

/** The four endpoint pickers, in the order they are shown. */
type Connection = "primary" | "auxiliary" | "primaryBackup" | "auxiliaryBackup";
type Selection = Readonly<Record<Connection, string>>;

const CONNECTIONS: readonly Connection[] = [
  "primary",
  "primaryBackup",
  "auxiliary",
  "auxiliaryBackup",
];

const CONTEXT_WINDOW_MIN = 8_000;
const CONTEXT_WINDOW_MAX = 2_000_000;
const THRESHOLD_MIN = 1_000;
const THRESHOLD_MAX = 1_000_000;

const WARNING_KEYS: Readonly<Record<string, TranslationKey>> = {
  unknown_model: "core.accounts.modelWarningUnknownModel",
  provider_family_mismatch: "core.accounts.modelWarningFamilyMismatch",
  window_above_catalog: "core.accounts.modelWarningWindowAboveCatalog",
  long_prompt_step: "core.accounts.modelWarningLongPromptStep",
  aux_inherited_from_primary: "core.accounts.modelWarningAuxInherited",
  backup_unusable: "core.accounts.modelWarningBackupUnusable",
};

const DEGRADED_KEYS: Readonly<Record<string, TranslationKey>> = {
  provider_inactive: "core.accounts.modelDegradedProviderInactive",
  invalid_threshold: "core.accounts.modelDegradedInvalidThreshold",
};

const CONNECTION_COPY: Readonly<
  Record<
    Connection,
    {
      readonly title: TranslationKey;
      readonly description: TranslationKey;
      readonly empty: TranslationKey;
    }
  >
> = {
  primary: {
    title: "core.accounts.modelSlotPrimaryTitle",
    description: "core.accounts.modelSlotPrimaryDescription",
    empty: "core.accounts.modelEndpointPlaceholder",
  },
  primaryBackup: {
    title: "core.accounts.modelBackupTitlePrimary",
    description: "core.accounts.modelBackupDescription",
    empty: "core.accounts.modelBackupNone",
  },
  auxiliary: {
    title: "core.accounts.modelSlotAuxiliaryTitle",
    description: "core.accounts.modelSlotAuxiliaryDescription",
    empty: "core.accounts.modelAuxSameAsPrimary",
  },
  auxiliaryBackup: {
    title: "core.accounts.modelBackupTitleAuxiliary",
    description: "core.accounts.modelBackupDescription",
    empty: "core.accounts.modelBackupNone",
  },
};

interface BudgetParse {
  readonly window: number | null;
  readonly threshold: number | null;
  readonly error: "range" | "order" | null;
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

function idText(value: number | null): string {
  return value === null ? "" : String(value);
}

function idOrNull(value: string): number | null {
  return value.length > 0 ? Number(value) : null;
}

/** The stored endpoint ids; an inherited slot is stored as NULL ("" here). */
function initialSelection(assignment: ModelAssignmentSchema): Selection {
  return {
    primary: idText(assignment.chat_provider_config_id),
    auxiliary: idText(assignment.aux_provider_config_id),
    primaryBackup: idText(assignment.chat_backup_provider_config_id),
    auxiliaryBackup: idText(assignment.aux_backup_provider_config_id),
  };
}

/** The label a stored endpoint keeps after it left the usable list. */
function storedLabel(
  assignment: ModelAssignmentSchema,
  connection: Connection,
): string | null {
  switch (connection) {
    case "primary":
      return assignment.chat_provider_label;
    case "auxiliary":
      return assignment.aux_provider_label;
    case "primaryBackup":
      return assignment.chat_backup_provider_label;
    case "auxiliaryBackup":
      return assignment.aux_backup_provider_label;
  }
}

function endpointLabel(endpoint: ChatEndpointSchema): string {
  return [endpoint.label, endpoint.provider, endpoint.base_url_host]
    .filter((part): part is string => Boolean(part))
    .join(" · ");
}

interface SaveBlockReason {
  readonly key: TranslationKey;
  readonly params?: Record<string, string>;
}

/** What still blocks the save, in the order the user sees it. */
function resolveSaveBlock(input: {
  readonly endpointsReady: boolean;
  readonly hasPrimary: boolean;
  readonly budgetError: BudgetParse["error"];
}): SaveBlockReason | null {
  if (!input.endpointsReady) {
    return { key: "core.accounts.modelSaveNeedsEndpoints" };
  }
  if (!input.hasPrimary) {
    return { key: "core.accounts.modelSaveNeedsPrimary" };
  }
  if (input.budgetError === "range") {
    return { key: "core.accounts.modelSaveNeedsBudgetRange" };
  }
  if (input.budgetError === "order") {
    return { key: "core.accounts.modelSaveNeedsBudgetOrder" };
  }
  return null;
}

/** The read-only model, effort, version, and test state of one endpoint. */
function EndpointDetail({
  endpoint,
  inheritedFrom,
}: {
  readonly endpoint: ChatEndpointSchema | undefined;
  readonly inheritedFrom: ChatEndpointSchema | undefined;
}) {
  const { t, formatDateTime } = useI18n();
  const shown = endpoint ?? inheritedFrom;
  if (shown === undefined) {
    return null;
  }
  return (
    <dl className="accounts-model__endpoint-detail">
      <div>
        <dt>{t("core.accounts.modelName")}</dt>
        <dd>
          <code>{shown.model ?? "—"}</code>
        </dd>
      </div>
      <div>
        <dt>{t("core.accounts.modelEffort")}</dt>
        <dd>
          {shown.reasoning_effort ? (
            <code>{shown.reasoning_effort}</code>
          ) : (
            t("core.accounts.modelEffortOmitted")
          )}
        </dd>
      </div>
      {shown.model_version ? (
        <div>
          <dt>{t("core.accounts.modelVersion")}</dt>
          <dd>{shown.model_version}</dd>
        </div>
      ) : null}
      <div>
        <dt>{t("core.accounts.modelVerified")}</dt>
        <dd>
          {shown.verified_at ? (
            <time dateTime={shown.verified_at}>
              {formatDateTime(shown.verified_at)}
            </time>
          ) : (
            t("core.accounts.modelNotVerified")
          )}
        </dd>
      </div>
    </dl>
  );
}

interface EndpointPickerProps {
  readonly idPrefix: string;
  readonly connection: Connection;
  readonly value: string;
  readonly emptyLabel: string;
  readonly endpoints: readonly ChatEndpointSchema[];
  readonly allEndpoints: readonly ChatEndpointSchema[];
  readonly storedLabel: string | null;
  readonly inheritedFrom: ChatEndpointSchema | undefined;
  readonly disabled: boolean;
  readonly onChange: (value: string) => void;
}

/** One endpoint picker; the model and effort always come from the endpoint. */
function EndpointPicker({
  idPrefix,
  connection,
  value,
  emptyLabel,
  endpoints,
  allEndpoints,
  storedLabel: stored,
  inheritedFrom,
  disabled,
  onChange,
}: EndpointPickerProps) {
  const { t } = useI18n();
  const copy = CONNECTION_COPY[connection];
  const backup = connection === "primaryBackup" || connection === "auxiliaryBackup";
  const fieldId = `${idPrefix}-${connection}-endpoint`;
  const usable = endpoints.find((item) => String(item.id) === value);
  const known = allEndpoints.find((item) => String(item.id) === value);
  const unavailable = value.length > 0 && usable === undefined;
  return (
    <fieldset
      className={
        backup
          ? "accounts-model__slot accounts-model__slot--backup"
          : "accounts-model__slot"
      }
    >
      <legend className="accounts-model__slot-title">{t(copy.title)}</legend>
      <p className="accounts-model__slot-description">{t(copy.description)}</p>
      <label className="field" htmlFor={fieldId}>
        <span className="field-label">{t("core.accounts.modelEndpoint")}</span>
        <select
          id={fieldId}
          className="select"
          value={value}
          onChange={(event) => onChange(event.target.value)}
          disabled={disabled}
          data-autofocus={connection === "primary" ? true : undefined}
        >
          <option value="">{emptyLabel}</option>
          {endpoints.map((item) => (
            <option key={item.id} value={String(item.id)}>
              {endpointLabel(item)}
            </option>
          ))}
          {unavailable ? (
            <option value={value}>
              {t("core.accounts.modelEndpointUnavailable", {
                label: known?.label ?? stored ?? value,
              })}
            </option>
          ) : null}
        </select>
      </label>
      {unavailable ? (
        <small className="accounts-model__advisory">
          {t("core.accounts.modelEndpointUnusable")}
        </small>
      ) : null}
      <EndpointDetail
        endpoint={known}
        inheritedFrom={value.length === 0 ? inheritedFrom : undefined}
      />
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

interface DialogFeedbackProps {
  readonly error: string | null;
  readonly blockReason: SaveBlockReason | null;
}

/** Local validation, server rejection, or the specific save blocker. */
function DialogFeedback({
  error,
  blockReason,
}: DialogFeedbackProps) {
  const { t } = useI18n();
  if (error) {
    return (
      <p className="accounts-form__error" role="alert">
        <Icon name="info" size={15} />
        {error}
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
 * Root editor for one account's endpoint assignment: a primary and an
 * auxiliary AI endpoint, each with an optional backup, and the context budget.
 *
 * The account stores endpoint row ids only. The model and reasoning effort are
 * always the endpoint's own and are shown here read-only. The server tests any
 * chosen endpoint that has not passed a test yet before it saves, so this
 * dialog runs no probe of its own.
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
  const idPrefix = useId();
  const [selection, setSelection] = useState<Selection>(() =>
    initialSelection(assignment),
  );
  const [windowText, setWindowText] = useState(() =>
    idText(assignment.chat_context_window_tokens),
  );
  const [thresholdText, setThresholdText] = useState(() =>
    idText(assignment.chat_compaction_threshold_tokens),
  );
  const [confirmingReset, setConfirmingReset] = useState(false);

  const endpointsQuery = useListChatEndpoints({
    query: { retry: false, staleTime: 60_000 },
  });
  const allEndpoints = endpointsQuery.data?.items ?? [];
  const endpoints = allEndpoints.filter(
    (item) => item.is_active && item.provider !== "none" && item.configured,
  );
  const name = account.display_name ?? account.username;
  const budget = parseBudget(windowText, thresholdText);
  const endpointsReady = !endpointsQuery.isPending && !endpointsQuery.isError;

  const endpointOf = (value: string): ChatEndpointSchema | undefined =>
    value.length === 0
      ? undefined
      : allEndpoints.find((item) => String(item.id) === value);
  const auxInherits = selection.auxiliary.length === 0;
  const anyUnverified = CONNECTIONS.some((connection) => {
    const endpoint = endpointOf(selection[connection]);
    return endpoint !== undefined && !endpoint.verified_at;
  });

  const saveBlock = resolveSaveBlock({
    endpointsReady,
    hasPrimary: selection.primary.length > 0,
    budgetError: budget.error,
  });
  const saveAllowed = !submitting && saveBlock === null;
  const saveReasonId = `${idPrefix}-save-reason`;
  let submitLabel = t("core.accounts.modelSave");
  if (submitting) {
    submitLabel = anyUnverified
      ? t("core.accounts.modelTestingAndSaving")
      : t("core.accounts.modelSaving");
  }

  const emptyLabel = (connection: Connection): string => {
    if (connection === "auxiliaryBackup" && auxInherits) {
      return t("core.accounts.modelAuxBackupSameAsPrimary");
    }
    return t(CONNECTION_COPY[connection].empty);
  };
  const inheritedFrom = (connection: Connection): ChatEndpointSchema | undefined => {
    if (connection === "auxiliary") {
      return endpointOf(selection.primary);
    }
    if (connection === "auxiliaryBackup" && auxInherits) {
      return endpointOf(selection.primaryBackup);
    }
    return undefined;
  };

  const submit = () => {
    if (!saveAllowed) {
      return;
    }
    onSave({
      chat_provider_config_id: Number(selection.primary),
      aux_provider_config_id: idOrNull(selection.auxiliary),
      chat_backup_provider_config_id: idOrNull(selection.primaryBackup),
      aux_backup_provider_config_id: idOrNull(selection.auxiliaryBackup),
      context_window_tokens: budget.window,
      compaction_threshold_tokens: budget.threshold,
    });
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
            {submitLabel}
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
      {endpointsReady && endpoints.length === 0 ? (
        <p className="accounts-model__advisory">
          {t("core.accounts.modelEndpointEmpty")}
        </p>
      ) : null}

      <div className="accounts-model__slots">
        {CONNECTIONS.map((connection) => (
          <EndpointPicker
            key={connection}
            idPrefix={idPrefix}
            connection={connection}
            value={selection[connection]}
            emptyLabel={emptyLabel(connection)}
            endpoints={endpoints}
            allEndpoints={allEndpoints}
            storedLabel={storedLabel(assignment, connection)}
            inheritedFrom={inheritedFrom(connection)}
            disabled={submitting || !endpointsReady}
            onChange={(value) =>
              setSelection((current) => ({ ...current, [connection]: value }))
            }
          />
        ))}
      </div>

      {anyUnverified ? (
        <p className="accounts-model__advisory">
          {t("core.accounts.modelSaveTestsUnverified")}
        </p>
      ) : null}

      <BudgetSection
        idPrefix={idPrefix}
        windowText={windowText}
        thresholdText={thresholdText}
        budget={budget}
        disabled={submitting}
        onWindowChange={setWindowText}
        onThresholdChange={setThresholdText}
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

      <DialogFeedback error={error} blockReason={saveBlock} />
    </AccountDialog>
  );
}
