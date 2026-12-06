import { useQueryClient } from "@tanstack/react-query";

import { Icon } from "../../component/Icon";
import {
  getListStorageCleanupNoticesQueryKey,
  useDismissStorageCleanupNotice,
  useListStorageCleanupNotices,
} from "../../generated-apis-types/trash/trash";
import type { StorageCleanupNoticeSchema } from "../../generated-apis-types/schemas";
import { useI18n } from "../../i18n";

const VISIBLE = 3;

function noticeKey(notice: StorageCleanupNoticeSchema) {
  return notice.action === "empty_basket" ? "trash.notice.basket" : "trash.notice.versions";
}

/**
 * What an administrator's storage cleanup removed from this account, read from
 * the owner's own notice rows. Dismissing one hides it for good.
 */
export function CleanupNotices() {
  const { t, formatDate, formatBytes, tp } = useI18n();
  const queryClient = useQueryClient();
  const notices = useListStorageCleanupNotices({ query: { staleTime: 60_000 } });
  const dismiss = useDismissStorageCleanupNotice({
    mutation: {
      onSettled: () =>
        void queryClient.invalidateQueries({
          queryKey: getListStorageCleanupNoticesQueryKey(),
        }),
    },
  });
  const rows = (notices.data?.notices ?? []).slice(0, VISIBLE);
  if (rows.length === 0) {
    return null;
  }
  return (
    <ul className="trash-notices" aria-label={t("trash.notice.label")}>
      {rows.map((notice) => (
        <li key={notice.id} className="trash-notice">
          <Icon name="info" size={14} />
          <span className="trash-notice__text">
            {tp(noticeKey(notice), notice.items, {
              date: formatDate(notice.created_at),
            })}
            <span className="trash-muted trash-notice__size">
              {t("trash.notice.size", { size: formatBytes(notice.bytes) })}
            </span>
          </span>
          <button
            type="button"
            className="trash-text-button"
            aria-label={t("trash.notice.dismissAria")}
            disabled={dismiss.isPending}
            onClick={() => dismiss.mutate({ noticeId: notice.id })}
          >
            {t("trash.notice.dismiss")}
          </button>
        </li>
      ))}
    </ul>
  );
}
