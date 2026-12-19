import { googleRedirectKey, type GoogleRedirectNotice } from "../../auth/google-redirect";
import { Icon } from "../../component/Icon";
import { useI18n } from "../../i18n";

/** What happened on Google's page, in one line, until the reader dismisses it. */
export function RedirectNotice({
  notice,
  onDismiss,
}: {
  readonly notice: GoogleRedirectNotice;
  readonly onDismiss: () => void;
}) {
  const { t } = useI18n();
  const ok = notice.kind === "linked";
  return (
    <div
      className={`connectors-notice connectors-notice--${ok ? "ok" : "error"}`}
      role={ok ? "status" : "alert"}
    >
      <Icon name={ok ? "check" : "info"} size={16} />
      <p>{t(googleRedirectKey(notice))}</p>
      <button
        type="button"
        className="connectors-notice__close"
        onClick={onDismiss}
        aria-label={t("connectors.redirect.dismiss")}
      >
        <Icon name="close" size={14} />
      </button>
    </div>
  );
}
