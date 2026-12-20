import { useId } from "react";

import { Icon } from "../../component/Icon";
import { useI18n, type TranslationKey } from "../../i18n";
import { SCHEDULE_GRANTS, normalizeGrants, type ScheduleGrant } from "../schedule-rules";
import "./grant-list.css";

const GRANT_COPY: Readonly<
  Record<ScheduleGrant, { readonly label: TranslationKey; readonly hint: TranslationKey }>
> = {
  gmail_send: { label: "schedules.grants.gmail_send", hint: "schedules.grants.gmail_sendHint" },
  gmail_trash: { label: "schedules.grants.gmail_trash", hint: "schedules.grants.gmail_trashHint" },
  calendar_create_event: {
    label: "schedules.grants.calendar_create_event",
    hint: "schedules.grants.calendar_create_eventHint",
  },
  calendar_update_event: {
    label: "schedules.grants.calendar_update_event",
    hint: "schedules.grants.calendar_update_eventHint",
  },
  calendar_delete_event: {
    label: "schedules.grants.calendar_delete_event",
    hint: "schedules.grants.calendar_delete_eventHint",
  },
};

interface GrantListProps {
  readonly value: readonly ScheduleGrant[];
  /** Omitted: a read-only list of what the schedule may do. */
  readonly onChange?: (grants: ScheduleGrant[]) => void;
  readonly disabled?: boolean;
}

/**
 * The Google actions a schedule's runs may take without asking: the shared
 * risk warning once, a select-all or clear-all toggle, then one full-width
 * row per action (checkbox, short label, one muted line). One column at
 * every width. Used by the schedule form and the agent's request card.
 */
export function GrantList({ value, onChange, disabled = false }: GrantListProps) {
  const { t } = useI18n();
  const id = useId();
  const editable = onChange !== undefined;
  const all = value.length === SCHEDULE_GRANTS.length;
  const toggle = (grant: ScheduleGrant, checked: boolean) => {
    if (!onChange) {
      return;
    }
    const next = checked ? [...value, grant] : value.filter((item) => item !== grant);
    onChange(normalizeGrants(next));
  };
  return (
    <div className="grant-list">
      <p className="grant-list__warning" id={`${id}-warning`}>
        <Icon name="info" size={13} />
        {t("schedules.form.googleWarning")}
      </p>
      {editable ? (
        <div className="grant-list__bar">
          <button
            type="button"
            className="grant-list__toggle"
            disabled={disabled}
            onClick={() => onChange(all ? [] : [...SCHEDULE_GRANTS])}
          >
            {all ? t("schedules.grants.clearAll") : t("schedules.grants.selectAll")}
          </button>
        </div>
      ) : null}
      <ul className="grant-list__rows">
        {SCHEDULE_GRANTS.map((grant) => {
          const checked = value.includes(grant);
          const copy = GRANT_COPY[grant];
          const hintId = `${id}-${grant}`;
          return (
            <li key={grant}>
              <label className={`grant-list__row${editable ? "" : " is-static"}`}>
                <input
                  type="checkbox"
                  checked={checked}
                  disabled={disabled || !editable}
                  aria-describedby={`${hintId} ${id}-warning`}
                  onChange={(event) => toggle(grant, event.currentTarget.checked)}
                />
                <span className="grant-list__text">
                  <strong>{t(copy.label)}</strong>
                  <span className="grant-list__hint" id={hintId}>
                    {t(copy.hint)}
                  </span>
                </span>
              </label>
            </li>
          );
        })}
      </ul>
    </div>
  );
}
