import { Icon } from "../../component/Icon";
import { useI18n } from "../../i18n";
import { scheduleDividerKey, type ScheduleMark } from "../schedule";

/**
 * The rule shown where a schedule fired: which schedule, and when. It stands
 * in for the notification entry, which the person never wrote.
 */
export function ScheduleDivider({
  entryId,
  mark,
  createdAt,
}: {
  readonly entryId: number;
  readonly mark: ScheduleMark;
  readonly createdAt: string;
}) {
  const { t, tp, formatDateTime } = useI18n();
  const at = mark.scheduledFor ?? createdAt;
  const time = formatDateTime(at);
  const kind = scheduleDividerKey(mark);
  let label: string;
  if (kind === "manual") {
    label = t("chat.schedule.dividerManual", { name: mark.name, time });
  } else if (kind === "merged") {
    label = tp("chat.schedule.dividerMerged", mark.mergedCount, { name: mark.name });
  } else {
    label = t("chat.schedule.divider", { name: mark.name, time });
  }
  return (
    <div
      className="wakeup-divider schedule-divider"
      role="separator"
      aria-label={label}
      data-entry-id={entryId}
    >
      <span className="wakeup-divider__label schedule-divider__label">
        <Icon name="clock" size={12} />
        <time dateTime={at} title={time}>
          {label}
        </time>
      </span>
    </div>
  );
}
