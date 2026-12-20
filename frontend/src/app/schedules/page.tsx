import { Link, useSearchParams } from "react-router-dom";

import { Button } from "../component/Button";
import { EmptyState } from "../component/EmptyState";
import { EnableSwitch } from "../component/EnableSwitch";
import { Icon } from "../component/Icon";
import { QueryState } from "../component/QueryState";
import { useListAgentSchedules } from "../generated-apis-types/agent/agent";
import type { AgentScheduleSchema } from "../generated-apis-types/schemas";
import { useI18n } from "../i18n";
import { RunStatus } from "./component/RunStatus";
import { SchedulesHeader } from "./component/SchedulesHeader";
import { ScheduleDialog } from "./component/ScheduleDialog";
import { useScheduleCopy } from "./hook/useScheduleCopy";
import { useScheduleToggle } from "./hook/useScheduleToggle";
import {
  isRunActive,
  lastRunState,
  scheduleTiming,
  sortSchedules,
} from "./schedule-rules";
import { formatRunTime, recurrenceSummary } from "./schedule-text";
import "./schedules.css";

const NEW_PARAM = "new";
// While a run is under way the list looks again, so its status settles.
const ACTIVE_REFRESH_MS = 10_000;

/**
 * Schedules: standing instructions the assistant carries out on a timetable,
 * one row each, soonest next run first, under the Library-style header whose
 * breadcrumb is the workspace title. `?new=1` opens the create dialog.
 */
export function SchedulesPage() {
  const { t } = useI18n();
  const [params, setParams] = useSearchParams();
  const query = useListAgentSchedules({
    query: {
      refetchInterval: (current) =>
        current.state.data?.resources.some(isRunActive) ? ACTIVE_REFRESH_MS : false,
    },
  });
  const schedules = sortSchedules(query.data?.resources ?? []);
  const adding = params.get(NEW_PARAM) === "1";

  const setAdding = (open: boolean) => {
    setParams(
      (current) => {
        const next = new URLSearchParams(current);
        if (open) {
          next.set(NEW_PARAM, "1");
        } else {
          next.delete(NEW_PARAM);
        }
        return next;
      },
      { replace: !open },
    );
  };

  const addButton = (
    <Button variant="primary" size="sm" onClick={() => setAdding(true)}>
      <Icon name="plus" size={14} />
      {t("schedules.page.add")}
    </Button>
  );

  return (
    <div className="schedules-page">
      <SchedulesHeader view={{ kind: "list" }} tools={addButton} />
      <div className="content-container schedules-canvas">
        <h1 className="visually-hidden">{t("schedules.page.title")}</h1>
        <p className="schedules-intro">{t("schedules.page.description")}</p>
        <QueryState
          loading={query.isPending}
          error={query.error}
          loadingLabel={t("schedules.page.loading")}
          empty={schedules.length === 0}
          emptyState={
            <EmptyState
              icon="clock"
              title={t("schedules.empty.title")}
              description={t("schedules.empty.description")}
              aside={<span className="schedule-muted">{t("schedules.empty.aside")}</span>}
            />
          }
        >
          <ul className="schedule-list" aria-label={t("schedules.page.listLabel")}>
            {schedules.map((schedule) => (
              <ScheduleRow key={schedule.id} schedule={schedule} />
            ))}
          </ul>
        </QueryState>
      </div>
      {adding ? <ScheduleDialog onClose={() => setAdding(false)} /> : null}
    </div>
  );
}

function ScheduleRow({ schedule }: { readonly schedule: AgentScheduleSchema }) {
  const copy = useScheduleCopy();
  const { t, locale, browserZone } = copy;
  const { formatRelative, formatDateTime } = useI18n();
  const { toggle, pending } = useScheduleToggle();
  const lastAt = schedule.last_run?.at ?? null;
  return (
    <li className={`schedule-row${schedule.enabled ? "" : " is-off"}`}>
      <Link
        to={`/schedules/${schedule.id}`}
        className="schedule-row__link"
        aria-label={t("schedules.row.open", { name: schedule.name })}
      >
        <span className="schedule-row__name">{schedule.name}</span>
        <span className="schedule-row__summary">
          {recurrenceSummary(scheduleTiming(schedule), copy, browserZone)}
        </span>
        <span className="schedule-row__status">
          {schedule.enabled && schedule.next_run_at ? (
            <time dateTime={schedule.next_run_at} title={formatDateTime(schedule.next_run_at)}>
              {t("schedules.row.next", { time: formatRunTime(schedule.next_run_at, locale) })}
            </time>
          ) : (
            <span>{t("schedules.row.paused")}</span>
          )}
          <span aria-hidden="true">·</span>
          <RunStatus state={lastRunState(schedule)} prefix />
          {lastAt ? (
            <time dateTime={lastAt} title={formatDateTime(lastAt)}>
              {formatRelative(lastAt)}
            </time>
          ) : null}
        </span>
        <Icon name="chevron-right" size={16} className="schedule-row__chevron" />
      </Link>
      <div className="schedule-row__switch">
        <span className="schedule-row__switch-label" aria-hidden="true">
          {schedule.enabled ? t("schedules.row.on") : t("schedules.row.paused")}
        </span>
        <EnableSwitch
          checked={schedule.enabled}
          disabled={pending}
          label={t("schedules.row.toggle", { name: schedule.name })}
          onChange={(enabled) => void toggle(schedule, enabled)}
        />
      </div>
    </li>
  );
}
