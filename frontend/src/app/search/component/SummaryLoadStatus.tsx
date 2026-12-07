import { Button } from "../../component/Button";
import { Icon } from "../../component/Icon";
import { Loader } from "../../component/Loader";
import { useI18n } from "../../i18n";
import type { SummaryLoadState } from "./summary-card";

interface SummaryLoadStatusProps {
  readonly state: SummaryLoadState;
  readonly onRetry: () => void;
}

/**
 * The polite live status under an expanded summary card: a small loader while
 * the whole summary loads, and on failure a note that only the snippet is
 * shown, with Retry unless the summary no longer exists. The region stays
 * mounted (empty while idle) so screen readers announce each change.
 */
export function SummaryLoadStatus({ state, onRetry }: SummaryLoadStatusProps) {
  const { t } = useI18n();

  return (
    <div className="search-result__load" aria-live="polite">
      {state === "loading" ? (
        <span className="search-result__load-row">
          <Loader size={14} label={t("insights.search.card.loadingFull")} />
          <span aria-hidden="true">{t("insights.search.card.loadingFull")}</span>
        </span>
      ) : null}
      {state === "error" || state === "gone" ? (
        <span className="search-result__load-row search-result__load-row--error">
          <Icon name="info" size={14} className="search-result__load-icon" />
          <span>
            {t(
              state === "gone"
                ? "insights.search.card.summaryGone"
                : "insights.search.card.loadFailed",
            )}
          </span>
          {state === "error" ? (
            <Button type="button" variant="ghost" size="sm" onClick={onRetry}>
              {t("insights.search.card.retry")}
            </Button>
          ) : null}
        </span>
      ) : null}
    </div>
  );
}
