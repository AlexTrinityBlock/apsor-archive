import { Badge } from "../../component/Badge";
import { Button } from "../../component/Button";
import { Icon } from "../../component/Icon";
import { useI18n } from "../../i18n";
import { isFailureCategory, isNonRetryableCategory } from "../provider-error";
import type { RetryState } from "../types";
import { FailureHeadline, ProviderErrorBlock } from "./ProviderErrorBlock";

interface RetryBarProps {
  readonly state: RetryState;
  readonly disabled: boolean;
  readonly onRetry: () => void;
}

/**
 * A compact archive notice for an unfinished run.
 *
 * Retry creates a new run for the same user entry; it never appends a second
 * marginalium. The button is disabled while another stream is in flight.
 */
export function RetryBar({ state, disabled, onRetry }: RetryBarProps) {
  const { t } = useI18n();
  if (!state.retryable) {
    return null;
  }

  // A stream failure has no other surface, so it is announced as an alert;
  // a limit stop sits under an assistant entry that already explains it.
  const urgent = state.reason === "stream_failure";
  const known = isFailureCategory(state.errorCode);
  // A key, balance, or model name cannot be fixed by retrying: the category
  // hint says who can fix it, and the button says a retry is a long shot.
  const hopeless = isNonRetryableCategory(state.errorCode);
  return (
    <section className="chat-retry" aria-label={t("chat.retry.aria")}>
      <span className="chat-retry__mark" aria-hidden="true">
        <Icon name="history" size={16} />
      </span>

      <div className="chat-retry__copy">
        {/* Only the headline is announced; the details stay outside it. */}
        <div
          role={urgent ? "alert" : "status"}
          aria-live={urgent ? "assertive" : "polite"}
        >
          <p className="eyebrow">{t("chat.retry.eyebrow")}</p>
          {known ? (
            // The headline names what really failed and who can fix it.
            <FailureHeadline code={state.errorCode} fallbackTitle={null} />
          ) : (
            <strong>{t("chat.retry.title")}</strong>
          )}
        </div>
        {hopeless ? null : (
          <p className="chat-retry__body">{t("chat.retry.body")}</p>
        )}
        {!known && (state.errorCode || state.errorDetail) ? (
          <p className="chat-retry__detail">
            {state.errorCode ? <Badge tone="ochre">{state.errorCode}</Badge> : null}
            {state.errorDetail ? <span>{state.errorDetail}</span> : null}
          </p>
        ) : null}
        <ProviderErrorBlock
          details={state.provider ?? null}
          serverDetail={known ? state.errorDetail : null}
        />
        <p className="chat-retry__note">{t("chat.retry.note")}</p>
      </div>

      <Button
        variant="secondary"
        size="sm"
        className="chat-retry__action"
        onClick={onRetry}
        disabled={disabled}
        aria-label={t(
          hopeless ? "chat.retry.actionAnywayAria" : "chat.retry.actionAria",
        )}
      >
        <Icon name="history" size={14} />
        {t(hopeless ? "chat.retry.actionAnyway" : "chat.retry.action")}
      </Button>
    </section>
  );
}
