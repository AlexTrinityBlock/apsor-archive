import type { ReactNode } from "react";
import { readWakeupNotice } from "../wakeup";
import { readScheduleNotice, scheduleFailureKey } from "../schedule";
import { Icon } from "../../component/Icon";
import type { AgentEntrySchema } from "../../generated-apis-types/schemas";
import { useI18n, type TranslationKey } from "../../i18n";
import { readProviderErrorDetails } from "../provider-error";
import {
  noticeText,
  readProviderFailureNotice,
  type ProviderFailureAction,
  type ProviderFailureNotice,
} from "../types";
import { ProviderErrorBlock } from "./ProviderErrorBlock";

const ACTION_KEYS: Readonly<Record<ProviderFailureAction, TranslationKey>> = {
  compaction: "chat.notice.providerFailure.compaction",
  retry: "chat.notice.providerFailure.retry",
  continue: "chat.notice.providerFailure.continue",
  stopped: "chat.notice.providerFailure.stopped",
};

/**
 * A provider failure the run recorded: what failed, where, and what the
 * assistant did next. The notice's model-visible message is never shown.
 */
function ProviderFailureNoticeText({
  notice,
}: {
  readonly notice: ProviderFailureNotice;
}) {
  const { t } = useI18n();
  const failed =
    notice.endpoint !== null
      ? t("chat.notice.providerFailure.failedOn", {
          category: notice.category,
          endpoint: notice.endpoint,
        })
      : t("chat.notice.providerFailure.failed", { category: notice.category });
  const details = readProviderErrorDetails({
    category: notice.category,
    endpoint: notice.endpoint,
    model: notice.model,
    status_code: notice.statusCode,
    error_code: notice.errorCode,
    message: notice.message,
  });
  return (
    <div className="chat-notice__body">
      <p>
        {failed}
        {notice.action !== null ? ` ${t(ACTION_KEYS[notice.action])}` : null}
      </p>
      <ProviderErrorBlock details={details} />
    </div>
  );
}

/** A display-only notice from the application, not the model. */
export function NoticeEntry({ entry }: { readonly entry: AgentEntrySchema }) {
  const { t } = useI18n();
  const providerFailure = readProviderFailureNotice(entry);
  const wakeup = readWakeupNotice(entry);
  const schedule = readScheduleNotice(entry);
  let body: ReactNode;
  if (schedule !== null) {
    body = (
      <p>
        {t("chat.schedule.failed", {
          reason: t(scheduleFailureKey(schedule.errorCode)),
        })}
      </p>
    );
  } else if (wakeup !== null) {
    body = <p>{t("chat.wakeup.failed")}</p>;
  } else if (providerFailure !== null) {
    body = <ProviderFailureNoticeText notice={providerFailure} />;
  } else {
    body = <p>{noticeText(entry, t("chat.notice.fallback"))}</p>;
  }
  return (
    <aside className="chat-notice">
      <Icon name="info" size={15} />
      {body}
      <span className="chat-notice__entry">#{entry.id}</span>
    </aside>
  );
}
