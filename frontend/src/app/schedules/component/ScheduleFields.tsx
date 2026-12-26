import { useId, useState } from "react";
import { Link } from "react-router-dom";

import { Icon } from "../../component/Icon";
import { useListConnectors } from "../../generated-apis-types/connectors/connectors";
import { useI18n, type TranslationKey } from "../../i18n";
import { useScheduleCopy } from "../hook/useScheduleCopy";
import { scheduleModelText, useScheduleModels } from "../hook/useScheduleModels";
import {
  NAME_MAX_CHARS,
  PRESETS,
  costWarningMinutes,
  draftTiming,
  firstDayOfWeek,
  instructionChanged,
  instructionCounterFrom,
  runsPerDay,
  savedOverLimit,
  timeZoneOptions,
  validateDraft,
  weekdayOrder,
  zonedDate,
  type DraftErrorCode,
  type DraftErrors,
  type DraftField,
  type InstructionLimit,
  type IntervalUnit,
  type Preset,
  type ScheduleDraft,
  type ScheduleGrant,
} from "../schedule-rules";
import { previewText, weekdayName } from "../schedule-text";
import { GrantList } from "./GrantList";

const PRESET_KEYS: Readonly<Record<Preset, TranslationKey>> = {
  daily: "schedules.form.repeatDaily",
  weekdays: "schedules.form.repeatWeekdays",
  weekly: "schedules.form.repeatWeekly",
  interval: "schedules.form.repeatInterval",
  once: "schedules.form.repeatOnce",
};

const ERROR_KEYS: Readonly<Record<DraftErrorCode, TranslationKey>> = {
  nameRequired: "schedules.error.nameRequired",
  instructionRequired: "schedules.error.instructionRequired",
  instructionTooLong: "schedules.error.instructionTooLong",
  timeRequired: "schedules.error.timeRequired",
  daysRequired: "schedules.error.daysRequired",
  intervalMin: "schedules.error.intervalMin",
  intervalMax: "schedules.error.intervalMax",
  wholeNumber: "schedules.error.wholeNumber",
  dateRequired: "schedules.error.dateRequired",
  datePast: "schedules.error.datePast",
};

const INSTRUCTION_ROWS_MIN = 5;
const INSTRUCTION_ROWS_MAX = 12;
// A rough line length for growing the textarea with wrapped text.
const CHARS_PER_ROW = 72;

/** The element id of a form field, for focus and `aria-describedby`. */
export function fieldId(field: DraftField): string {
  return `schedule-field-${field}`;
}

function errorId(field: DraftField): string {
  return `${fieldId(field)}-error`;
}

function instructionRows(text: string): number {
  const rows = text
    .split("\n")
    .reduce((total, line) => total + Math.max(1, Math.ceil(line.length / CHARS_PER_ROW)), 0);
  return Math.min(INSTRUCTION_ROWS_MAX, Math.max(INSTRUCTION_ROWS_MIN, rows + 1));
}

function FieldError({
  field,
  code,
  alert,
  max,
}: {
  readonly field: DraftField;
  readonly code: DraftErrorCode | undefined;
  readonly alert: boolean;
  /** The formatted limit an over-limit error names. */
  readonly max?: string;
}) {
  const { t } = useI18n();
  if (code === undefined) {
    return null;
  }
  return (
    <p className="field-error schedule-field__error" id={errorId(field)} role={alert ? "alert" : undefined}>
      <Icon name="info" size={12} />
      {t(ERROR_KEYS[code], { max: max ?? "" })}
    </p>
  );
}

function describedBy(...ids: ReadonlyArray<string | false | null | undefined>): string | undefined {
  const value = ids.filter(Boolean).join(" ");
  return value.length > 0 ? value : undefined;
}

/** The instruction textarea with its help, the near-limit counter, and its error. */
function InstructionField({
  draft,
  error,
  alert,
  limit,
  autofocus,
  onBlur,
  onChange,
}: {
  readonly draft: ScheduleDraft;
  readonly error: DraftErrorCode | undefined;
  readonly alert: boolean;
  readonly limit: InstructionLimit;
  readonly autofocus: string | undefined;
  readonly onBlur: () => void;
  readonly onChange: (instruction: string) => void;
}) {
  const { t, formatNumber } = useI18n();
  const ids = useId();
  const max = formatNumber(limit.max);
  // A schedule saved under a higher limit: it runs whole, and only a change must fit.
  const keptLong = savedOverLimit(limit) && !instructionChanged(draft, limit.saved);
  return (
    <div className="field">
      <label className="field-label" htmlFor={fieldId("instruction")}>
        {t("schedules.form.instruction")}
      </label>
      <textarea
        id={fieldId("instruction")}
        className="textarea schedule-instruction"
        rows={instructionRows(draft.instruction)}
        maxLength={keptLong ? undefined : limit.max}
        value={draft.instruction}
        placeholder={t("schedules.form.instructionPlaceholder")}
        aria-invalid={error ? true : undefined}
        aria-describedby={describedBy(`${ids}-instruction-help`, error && errorId("instruction"))}
        data-autofocus={autofocus}
        onBlur={onBlur}
        onChange={(event) => onChange(event.currentTarget.value)}
      />
      <span className="field-help" id={`${ids}-instruction-help`}>
        {t("schedules.form.instructionHelp")}
      </span>
      {keptLong ? (
        <span className="field-help">{t("schedules.form.instructionOverLimit", { max })}</span>
      ) : null}
      {draft.instruction.length >= instructionCounterFrom(limit.max) ? (
        <span className="field-help schedule-counter" aria-live="polite">
          {t("schedules.form.counter", { used: formatNumber(draft.instruction.length), max })}
        </span>
      ) : null}
      <FieldError field="instruction" code={error} alert={alert} max={max} />
    </div>
  );
}

interface ScheduleFieldsProps {
  readonly draft: ScheduleDraft;
  /** Errors to show: set on blur and on submit, cleared once fixed. */
  readonly errors: DraftErrors;
  /** Announce errors (`role="alert"`) only after a submit. */
  readonly alert: boolean;
  readonly now: Date;
  /** The stored instruction limit and the instruction as saved. */
  readonly limit: InstructionLimit;
  readonly focusField: DraftField | null;
  readonly onChange: (draft: ScheduleDraft) => void;
  readonly onBlur: (field: DraftField) => void;
}

/**
 * The schedule form, one field per row at every width, label above input:
 * what to do, when (only the control the chosen preset needs), the time
 * zone behind a Change link, a live preview, and the mail and calendar
 * opt-in with its warning always in view.
 */
export function ScheduleFields({
  draft,
  errors,
  alert,
  now,
  limit,
  focusField,
  onChange,
  onBlur,
}: ScheduleFieldsProps) {
  const { t, tp } = useI18n();
  const copy = useScheduleCopy();
  const ids = useId();
  const set = (patch: Partial<ScheduleDraft>) => onChange({ ...draft, ...patch });
  const autofocus = (field: DraftField) => (focusField === field ? "" : undefined);

  const interval = draft.preset === "interval";
  const cost = costWarningMinutes(draft);
  const timingErrors = validateDraft(draft, now);
  const preview =
    timingErrors.date || timingErrors.time || timingErrors.days || timingErrors.every
      ? null
      : previewText(draftTiming(draft), now, copy, copy.browserZone);

  return (
    <div className="schedule-fields">
      <div className="field">
        <label className="field-label" htmlFor={fieldId("name")}>
          {t("schedules.form.name")}
        </label>
        <input
          id={fieldId("name")}
          className="input"
          type="text"
          autoComplete="off"
          maxLength={NAME_MAX_CHARS}
          value={draft.name}
          placeholder={t("schedules.form.namePlaceholder")}
          aria-invalid={errors.name ? true : undefined}
          aria-describedby={describedBy(`${ids}-name-help`, errors.name && errorId("name"))}
          data-autofocus={autofocus("name")}
          onBlur={() => onBlur("name")}
          onChange={(event) => set({ name: event.currentTarget.value })}
        />
        <span className="field-help" id={`${ids}-name-help`}>
          {t("schedules.form.nameHelp")}
        </span>
        <FieldError field="name" code={errors.name} alert={alert} />
      </div>

      <InstructionField
        draft={draft}
        error={errors.instruction}
        alert={alert}
        limit={limit}
        autofocus={autofocus("instruction")}
        onBlur={() => onBlur("instruction")}
        onChange={(instruction) => set({ instruction })}
      />

      <div className="field">
        <label className="field-label" htmlFor={`${ids}-repeats`}>
          {t("schedules.form.repeats")}
        </label>
        <select
          id={`${ids}-repeats`}
          className="select"
          value={draft.preset}
          onChange={(event) => set({ preset: event.currentTarget.value as Preset })}
        >
          {PRESETS.map((preset) => (
            <option key={preset} value={preset}>
              {t(PRESET_KEYS[preset])}
            </option>
          ))}
        </select>
      </div>

      {draft.preset === "weekly" ? (
        <DayPicker
          days={draft.days}
          error={errors.days}
          alert={alert}
          autoFocus={focusField === "days"}
          onBlur={() => onBlur("days")}
          onChange={(days) => set({ days })}
        />
      ) : null}

      {draft.preset === "once" ? (
        <DateField
          value={draft.date}
          min={zonedDate(now, draft.timeZone)}
          error={errors.date}
          alert={alert}
          autoFocus={focusField === "date"}
          onBlur={() => onBlur("date")}
          onChange={(date) => set({ date })}
        />
      ) : null}

      {interval ? (
        <div className="field">
          <label className="field-label" htmlFor={fieldId("every")}>
            {t("schedules.form.every")}
          </label>
          <div className="schedule-every">
            <input
              id={fieldId("every")}
              className="input"
              type="text"
              inputMode="numeric"
              autoComplete="off"
              value={draft.every}
              aria-invalid={errors.every ? true : undefined}
              aria-describedby={describedBy(
                `${ids}-every-help`,
                cost !== null && `${ids}-cost`,
                errors.every && errorId("every"),
              )}
              data-autofocus={autofocus("every")}
              onBlur={() => onBlur("every")}
              onChange={(event) => set({ every: event.currentTarget.value })}
            />
            <select
              className="select"
              value={draft.unit}
              aria-label={t("schedules.form.unit")}
              onBlur={() => onBlur("every")}
              onChange={(event) => set({ unit: event.currentTarget.value as IntervalUnit })}
            >
              <option value="minutes">{t("schedules.form.unitMinutes")}</option>
              <option value="hours">{t("schedules.form.unitHours")}</option>
            </select>
          </div>
          <span className="field-help" id={`${ids}-every-help`}>
            {t("schedules.form.everyHelp")}
          </span>
          <p className="schedule-cost" id={`${ids}-cost`} aria-live="polite">
            {cost !== null ? (
              <>
                <Icon name="info" size={12} />
                {tp("schedules.cost.inline", runsPerDay(cost))}
              </>
            ) : null}
          </p>
          <FieldError field="every" code={errors.every} alert={alert} />
        </div>
      ) : (
        <div className="field">
          <label className="field-label" htmlFor={fieldId("time")}>
            {t("schedules.form.time")}
          </label>
          <input
            id={fieldId("time")}
            className="input schedule-time"
            type="time"
            required
            value={draft.time}
            aria-invalid={errors.time ? true : undefined}
            aria-describedby={describedBy(errors.time && errorId("time"))}
            data-autofocus={autofocus("time")}
            onBlur={() => onBlur("time")}
            onChange={(event) => set({ time: event.currentTarget.value })}
          />
          <FieldError field="time" code={errors.time} alert={alert} />
        </div>
      )}

      {interval ? null : (
        <ZoneField zone={draft.timeZone} onChange={(timeZone) => set({ timeZone })} />
      )}

      <p className="schedule-preview" aria-live="polite">
        {preview ? (
          <>
            {preview.main}
            {preview.local ? ` ${preview.local}` : null}
          </>
        ) : null}
      </p>

      <ModelField
        value={draft.chatEndpointId}
        onChange={(chatEndpointId) => set({ chatEndpointId })}
      />

      <GoogleField grants={draft.grants} onChange={(grants) => set({ grants })} />
    </div>
  );
}

/** The local date of a one-time run; it runs that day at the chosen time. */
function DateField({
  value,
  min,
  error,
  alert,
  autoFocus,
  onBlur,
  onChange,
}: {
  readonly value: string;
  readonly min: string;
  readonly error: DraftErrorCode | undefined;
  readonly alert: boolean;
  readonly autoFocus: boolean;
  readonly onBlur: () => void;
  readonly onChange: (date: string) => void;
}) {
  const { t } = useI18n();
  const helpId = `${fieldId("date")}-help`;
  return (
    <div className="field">
      <label className="field-label" htmlFor={fieldId("date")}>
        {t("schedules.form.date")}
      </label>
      <input
        id={fieldId("date")}
        className="input schedule-time"
        type="date"
        required
        min={min}
        value={value}
        aria-invalid={error ? true : undefined}
        aria-describedby={describedBy(helpId, error && errorId("date"))}
        data-autofocus={autoFocus ? "" : undefined}
        onBlur={onBlur}
        onChange={(event) => onChange(event.currentTarget.value)}
      />
      <span className="field-help" id={helpId}>
        {t("schedules.form.onceHelp")}
      </span>
      <FieldError field="date" code={error} alert={alert} />
    </div>
  );
}

function DayPicker({
  days,
  error,
  alert,
  autoFocus,
  onBlur,
  onChange,
}: {
  readonly days: readonly number[];
  readonly error: DraftErrorCode | undefined;
  readonly alert: boolean;
  readonly autoFocus: boolean;
  readonly onBlur: () => void;
  readonly onChange: (days: number[]) => void;
}) {
  const { t, locale } = useI18n();
  const order = weekdayOrder(firstDayOfWeek(locale));
  return (
    <fieldset
      className="schedule-days"
      aria-describedby={error ? errorId("days") : undefined}
      onBlur={(event) => {
        // Validate once focus leaves the whole group, not between chips.
        if (!event.currentTarget.contains(event.relatedTarget as Node | null)) {
          onBlur();
        }
      }}
    >
      <legend className="field-label">{t("schedules.form.days")}</legend>
      <div className="schedule-days__chips">
        {order.map((day, index) => {
          const checked = days.includes(day);
          return (
            <label key={day} className={`schedule-day${checked ? " is-checked" : ""}`}>
              <input
                id={index === 0 ? fieldId("days") : undefined}
                type="checkbox"
                checked={checked}
                data-autofocus={autoFocus && index === 0 ? "" : undefined}
                onChange={(event) =>
                  onChange(
                    event.currentTarget.checked
                      ? [...days, day]
                      : days.filter((item) => item !== day),
                  )
                }
              />
              <span>{weekdayName(day, locale)}</span>
            </label>
          );
        })}
      </div>
      <FieldError field="days" code={error} alert={alert} />
    </fieldset>
  );
}

/** "Times are in Asia/Taipei. Change": the zone list opens only when asked for. */
function ZoneField({
  zone,
  onChange,
}: {
  readonly zone: string;
  readonly onChange: (zone: string) => void;
}) {
  const { t } = useI18n();
  const id = useId();
  const [open, setOpen] = useState(false);
  if (!open) {
    return (
      <p className="field-help schedule-zone">
        {t("schedules.form.zoneLine", { zone })}{" "}
        <button type="button" className="schedule-link" onClick={() => setOpen(true)}>
          {t("schedules.form.zoneChange")}
        </button>
      </p>
    );
  }
  return (
    <div className="field">
      <label className="field-label" htmlFor={id}>
        {t("schedules.form.zone")}
      </label>
      <select
        id={id}
        className="select"
        value={zone}
        autoFocus
        onChange={(event) => onChange(event.currentTarget.value)}
      >
        {timeZoneOptions(zone).map((option) => (
          <option key={option} value={option}>
            {option}
          </option>
        ))}
      </select>
    </div>
  );
}

/**
 * The schedule's model: Default (the account's schedule slot), then the
 * endpoints the account may choose, then a stored choice that is no longer
 * available. Hidden when there is nothing to choose and nothing is stored.
 */
function ModelField({
  value,
  onChange,
}: {
  readonly value: number | null;
  readonly onChange: (value: number | null) => void;
}) {
  const { t } = useI18n();
  const id = useId();
  const models = useScheduleModels();
  // The value the dialog opened with keeps the field on screen while edited.
  const [initial] = useState(value);
  if (!models.visible(initial) && !models.visible(value)) {
    return null;
  }
  const unavailable =
    value !== null && !models.options.some((option) => option.id === value);
  return (
    <div className="field">
      <label className="field-label" htmlFor={id}>
        {t("schedules.form.model")}
      </label>
      <select
        id={id}
        className="select"
        value={value === null ? "" : String(value)}
        aria-describedby={`${id}-help`}
        onChange={(event) => {
          const next = event.currentTarget.value;
          onChange(next.length > 0 ? Number(next) : null);
        }}
      >
        <option value="">
          {scheduleModelText(models, null, t, {
            default: "schedules.form.modelDefault",
            unavailable: "schedules.form.modelUnavailable",
            plainDefault: "schedules.form.modelDefaultPlain",
          })}
        </option>
        {models.options.map((option) => (
          <option key={option.id} value={String(option.id)}>
            {option.label}
          </option>
        ))}
        {unavailable ? (
          <option value={String(value)}>
            {scheduleModelText(models, value, t, {
              default: "schedules.form.modelDefault",
              unavailable: "schedules.form.modelUnavailable",
              plainDefault: "schedules.form.modelDefaultPlain",
            })}
          </option>
        ) : null}
      </select>
      <p className="field-help" id={`${id}-help`}>
        {t("schedules.form.modelHelp")}
      </p>
    </div>
  );
}

/** The mail and calendar opt-ins; their consequence is shown before any is ticked. */
function GoogleField({
  grants,
  onChange,
}: {
  readonly grants: readonly ScheduleGrant[];
  readonly onChange: (grants: ScheduleGrant[]) => void;
}) {
  const { t } = useI18n();
  const connectors = useListConnectors({ query: { retry: false } });
  const connected =
    connectors.data === undefined ||
    connectors.data.connections.some((connection) => connection.provider === "google");
  // The link sits inside the translated sentence; split it around the slot.
  const [before, after] = t("schedules.form.googleNotConnected", { link: "\u0000" }).split("\u0000");
  return (
    <fieldset className="schedule-google">
      <legend className="field-label">{t("schedules.form.googleLegend")}</legend>
      <p className="field-help">{t("schedules.form.googleAuto")}</p>
      <GrantList value={grants} onChange={onChange} />
      {connected ? null : (
        <p className="field-help">
          {before}
          <Link to="/connectors" className="schedule-link">
            {t("core.nav.connectors")}
          </Link>
          {after}
        </p>
      )}
    </fieldset>
  );
}
