import { useId, useState } from "react";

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
import {
  assignedIds,
  assignmentPayload,
  CONNECTIONS,
  inheritsFrom,
  INFORMATIONAL_WARNINGS,
  initialSelection,
  MAX_GRANTED_ENDPOINTS,
  selectableRows,
  storedLabel,
  type Connection,
  type Selection,
} from "../model-assignment";
import { AccountDialog } from "./AccountDialog";
import "../accounts.css";


const THRESHOLD_MIN = 1_000;
const THRESHOLD_MAX = 1_000_000;

const WARNING_KEYS: Readonly<Record<string, TranslationKey>> = {
  unknown_model: "core.accounts.modelWarningUnknownModel",
  provider_family_mismatch: "core.accounts.modelWarningFamilyMismatch",
  threshold_above_window: "core.accounts.modelWarningThresholdAboveWindow",
  long_prompt_step: "core.accounts.modelWarningLongPromptStep",
  aux_inherited_from_primary: "core.accounts.modelWarningAuxInherited",
  schedule_inherited_from_primary: "core.accounts.modelWarningScheduleInherited",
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
  schedule: {
    title: "core.accounts.modelSlotScheduleTitle",
    description: "core.accounts.modelSlotScheduleDescription",
    empty: "core.accounts.modelAuxSameAsPrimary",
  },
  scheduleBackup: {
    title: "core.accounts.modelBackupTitleSchedule",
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
  readonly threshold: number | null;
  readonly error: "range" | null;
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

function parseBudget(thresholdText: string): BudgetParse {
  const threshold = parseInteger(thresholdText, THRESHOLD_MIN, THRESHOLD_MAX);
  if (threshold === "invalid") {
    return { threshold: null, error: "range" };
  }
  return { threshold, error: null };
}

function idText(value: number | null): string {
  return value === null ? "" : String(value);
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
  const fieldId = `${idPrefix}-${connection}-endpoint`;
  const usable = endpoints.find((item) => String(item.id) === value);
  const known = allEndpoints.find((item) => String(item.id) === value);
  const unavailable = value.length > 0 && usable === undefined;
  return (
    <fieldset className="accounts-model__slot">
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
        (warning) => !INFORMATIONAL_WARNINGS.has(warning),
      ) ? (
        <ul
          className="accounts-model__warnings"
          aria-label={t("core.accounts.modelWarningsTitle")}
        >
          {assignment.warnings
            .filter((warning) => !INFORMATIONAL_WARNINGS.has(warning))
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

interface SelectableSectionProps {
  readonly idPrefix: string;
  readonly name: string;
  readonly endpoints: readonly ChatEndpointSchema[];
  readonly allEndpoints: readonly ChatEndpointSchema[];
  readonly granted: ReadonlySet<number>;
  readonly storedGrants: readonly number[];
  readonly selection: Selection;
  readonly disabled: boolean;
  readonly onToggle: (id: number, checked: boolean) => void;
}

/**
 * The extra endpoints the account may choose for one conversation or one
 * schedule. Endpoints in a slot above are always included, so they show
 * checked and locked; a stored grant that is no longer usable can only be
 * unchecked.
 */
function SelectableSection({
  idPrefix,
  name,
  endpoints,
  allEndpoints,
  granted,
  storedGrants,
  selection,
  disabled,
  onToggle,
}: SelectableSectionProps) {
  const { t } = useI18n();
  const rows = selectableRows(endpoints, granted, storedGrants, selection);
  const assigned = assignedIds(selection);
  const extraUsable = endpoints.filter((endpoint) => !assigned.has(endpoint.id));
  const grantCount = [...granted].filter((id) => !assigned.has(id)).length;
  const full = grantCount >= MAX_GRANTED_ENDPOINTS;
  return (
    <fieldset className="accounts-model__selectable">
      <legend className="accounts-model__slot-title">
        {t("core.accounts.modelSelectableTitle")}
      </legend>
      <p className="accounts-model__slot-description">
        {t("core.accounts.modelSelectableDescription", { name })}
      </p>
      {extraUsable.length === 0 ? (
        <small className="field-help">{t("core.accounts.modelSelectableEmpty")}</small>
      ) : null}
      <ul className="accounts-model__selectable-list">
        {rows.map((row) => {
          const inputId = `${idPrefix}-selectable-${row.id}`;
          const known =
            row.endpoint ?? allEndpoints.find((item) => item.id === row.id);
          const label = row.endpoint
            ? endpointLabel(row.endpoint)
            : t("core.accounts.modelEndpointUnavailable", {
                label: known?.label ?? `#${row.id}`,
              });
          return (
            <li key={row.id}>
              <label className="accounts-model__selectable-row" htmlFor={inputId}>
                <input
                  id={inputId}
                  type="checkbox"
                  checked={row.checked}
                  disabled={
                    disabled || row.assigned || (!row.checked && full)
                  }
                  onChange={(event) => onToggle(row.id, event.target.checked)}
                />
                <span className="accounts-model__selectable-text">
                  <span>{label}</span>
                  {known?.model ? (
                    <code className="accounts-model__selectable-model">
                      {known.model}
                    </code>
                  ) : null}
                </span>
                {row.assigned ? (
                  <span className="accounts-model__selectable-badge">
                    {t("core.accounts.modelSelectableAssigned")}
                  </span>
                ) : null}
              </label>
              {row.unavailable ? (
                <small className="accounts-model__advisory">
                  {t("core.accounts.modelEndpointUnusable")}
                </small>
              ) : null}
            </li>
          );
        })}
      </ul>
    </fieldset>
  );
}

interface BudgetSectionProps {
  readonly idPrefix: string;
  readonly thresholdText: string;
  readonly budget: BudgetParse;
  readonly disabled: boolean;
  readonly onThresholdChange: (value: string) => void;
}

/**
 * The account's compaction threshold: its one total-context limit. The
 * model's own context window comes from the model catalog.
 */
function BudgetSection({
  idPrefix,
  thresholdText,
  budget,
  disabled,
  onThresholdChange,
}: BudgetSectionProps) {
  const { t } = useI18n();
  return (
    <section
      className="accounts-model__budget"
      aria-labelledby={`${idPrefix}-budget-title`}
    >
      <div className="accounts-model__budget-head">
        <h3 id={`${idPrefix}-budget-title`}>
          {t("core.accounts.modelBudgetTitle")}
        </h3>
      </div>
      <p className="accounts-model__budget-description">
        {t("core.accounts.modelBudgetDescription")}
      </p>
      <div className="accounts-model__budget-grid">
        <label className="field" htmlFor={`${idPrefix}-threshold`}>
          <span className="field-label">
            {t("core.accounts.modelCompactionThreshold")}
          </span>
          <input
            id={`${idPrefix}-threshold`}
            className={
              budget.error === "range"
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
            aria-invalid={budget.error === "range" ? true : undefined}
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
 * Root editor for one account's endpoint assignment: a primary, a schedule,
 * and an auxiliary AI endpoint, each with an optional backup, the extra
 * endpoints the account may choose, and the context budget.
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
  const [thresholdText, setThresholdText] = useState(() =>
    idText(assignment.chat_compaction_threshold_tokens),
  );
  const [confirmingReset, setConfirmingReset] = useState(false);
  const [granted, setGranted] = useState<ReadonlySet<number>>(
    () => new Set(assignment.granted_endpoint_ids),
  );

  const endpointsQuery = useListChatEndpoints({
    query: { retry: false, staleTime: 60_000 },
  });
  const allEndpoints = endpointsQuery.data?.items ?? [];
  const endpoints = allEndpoints.filter(
    (item) => item.is_active && item.provider !== "none" && item.configured,
  );
  const name = account.display_name ?? account.username;
  const budget = parseBudget(thresholdText);
  const endpointsReady = !endpointsQuery.isPending && !endpointsQuery.isError;

  const endpointOf = (value: string): ChatEndpointSchema | undefined =>
    value.length === 0
      ? undefined
      : allEndpoints.find((item) => String(item.id) === value);
  const anyUnverified =
    CONNECTIONS.some((connection) => {
      const endpoint = endpointOf(selection[connection]);
      return endpoint !== undefined && !endpoint.verified_at;
    }) ||
    [...granted].some((id) => {
      const endpoint = allEndpoints.find((item) => item.id === id);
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
    if (
      (connection === "auxiliaryBackup" || connection === "scheduleBackup") &&
      inheritsFrom(selection, connection) !== null
    ) {
      return t("core.accounts.modelAuxBackupSameAsPrimary");
    }
    return t(CONNECTION_COPY[connection].empty);
  };
  const inheritedFrom = (connection: Connection): ChatEndpointSchema | undefined => {
    const source = inheritsFrom(selection, connection);
    return source === null ? undefined : endpointOf(selection[source]);
  };

  const toggleGrant = (id: number, checked: boolean) =>
    setGranted((current) => {
      const next = new Set(current);
      if (checked) {
        next.add(id);
      } else {
        next.delete(id);
      }
      return next;
    });

  const submit = () => {
    if (!saveAllowed) {
      return;
    }
    onSave(assignmentPayload(selection, budget.threshold, granted));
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

      <SelectableSection
        idPrefix={idPrefix}
        name={name}
        endpoints={endpoints}
        allEndpoints={allEndpoints}
        granted={granted}
        storedGrants={assignment.granted_endpoint_ids}
        selection={selection}
        disabled={submitting || !endpointsReady}
        onToggle={toggleGrant}
      />

      {anyUnverified ? (
        <p className="accounts-model__advisory">
          {t("core.accounts.modelSaveTestsUnverified")}
        </p>
      ) : null}

      <BudgetSection
        idPrefix={idPrefix}
        thresholdText={thresholdText}
        budget={budget}
        disabled={submitting}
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
