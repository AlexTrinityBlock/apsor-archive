import { useI18n } from "../../i18n";

/** The rule shown where background work finished and the agent resumed. */
export function WakeupDivider({ entryId }: { readonly entryId: number }) {
  const { t } = useI18n();
  return (
    <div className="wakeup-divider" role="separator" data-entry-id={entryId}>
      <span className="wakeup-divider__label">{t("chat.wakeup.divider")}</span>
    </div>
  );
}
