import { Icon, type IconName } from "../../component/Icon";
import { useI18n } from "../../i18n";
import type { RunState } from "../schedule-rules";
import { RUN_STATE_KEYS } from "../schedule-text";

const ICONS: Readonly<Record<Exclude<RunState, "running">, IconName>> = {
  never: "ring",
  done: "check",
  waiting: "info",
  failed: "close",
  cancelled: "stop",
};

/** A run's state as text plus an icon, never colour alone. */
export function RunStatus({
  state,
  prefix = false,
}: {
  readonly state: RunState;
  /** Read "Last: Done" rather than "Done". */
  readonly prefix?: boolean;
}) {
  const { t } = useI18n();
  const label = t(RUN_STATE_KEYS[state]);
  return (
    <span className={`schedule-status schedule-status--${state}`}>
      {state === "running" ? (
        <span className="schedule-status__spinner" aria-hidden="true" />
      ) : (
        <Icon name={ICONS[state]} size={12} />
      )}
      {prefix ? t("schedules.row.last", { status: label }) : label}
    </span>
  );
}
