import { useI18n } from "../../i18n";
import {
  failureHintKey,
  failureTitleKey,
  isFailureCategory,
  providerErrorRows,
  type ProviderErrorDetails,
} from "../provider-error";

/** The plain-language headline and hint of one failure category. */
export function FailureHeadline({
  code,
  fallbackTitle,
}: {
  readonly code: string | null;
  readonly fallbackTitle: string | null;
}) {
  const { t } = useI18n();
  if (isFailureCategory(code)) {
    return (
      <>
        <strong>{t(failureTitleKey(code))}</strong>
        <p>{t(failureHintKey(code))}</p>
      </>
    );
  }
  return fallbackTitle !== null ? <strong>{fallbackTitle}</strong> : null;
}

/**
 * A collapsible block with the provider's own, redacted error: status, code,
 * message, request id, endpoint, model, attempt, finish reason. The server
 * detail line comes first. Archive content and provider text are shown as
 * they are, never translated.
 */
export function ProviderErrorBlock({
  details,
  serverDetail,
}: {
  readonly details: ProviderErrorDetails | null;
  readonly serverDetail?: string | null;
}) {
  const { t } = useI18n();
  const rows = details === null ? [] : providerErrorRows(details);
  if (rows.length === 0 && !serverDetail) {
    return null;
  }
  return (
    <details className="chat-provider-error">
      <summary>{t("chat.failure.details.summary")}</summary>
      {serverDetail ? (
        <p className="chat-provider-error__server">{serverDetail}</p>
      ) : null}
      {rows.length > 0 ? (
        <dl>
          {rows.map((row) => (
            <div key={row.key}>
              <dt>{t(row.key)}</dt>
              <dd>{row.value}</dd>
            </div>
          ))}
        </dl>
      ) : null}
    </details>
  );
}
