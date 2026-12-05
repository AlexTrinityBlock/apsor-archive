import type { ReactNode } from "react";

import { Icon } from "../../component/Icon";
import { useI18n } from "../../i18n";
import {
  failureHintKey,
  failureTitleKey,
  isFailureCategory,
  providerAttemptRows,
  providerErrorRows,
  recoveredFailureCopy,
  type FailureRecovery,
  type ProviderErrorDetails,
  type ProviderErrorRow,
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
        <strong className="chat-failure__title">{t(failureTitleKey(code))}</strong>
        <p className="chat-failure__line">{t(failureHintKey(code))}</p>
      </>
    );
  }
  return fallbackTitle !== null ? (
    <strong className="chat-failure__title">{fallbackTitle}</strong>
  ) : null;
}

function DetailRows({ rows }: { readonly rows: readonly ProviderErrorRow[] }) {
  const { t } = useI18n();
  return (
    <dl>
      {rows.map((row) => (
        <div key={row.key}>
          <dt>{t(row.key)}</dt>
          <dd>{row.value}</dd>
        </div>
      ))}
    </dl>
  );
}

/**
 * A collapsible block with the provider's own, redacted error: status, code,
 * message, request id, endpoint, model, attempt, finish reason, and any
 * earlier failure on another endpoint (the primary before the backup). The
 * server detail line comes first. Provider text is shown as it is, never
 * translated.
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
  const attempts = details?.attempts ?? [];
  if (rows.length === 0 && attempts.length === 0 && !serverDetail) {
    return null;
  }
  return (
    <details className="chat-provider-error">
      <summary>{t("chat.failure.details.summary")}</summary>
      {serverDetail ? (
        <p className="chat-provider-error__server">{serverDetail}</p>
      ) : null}
      {rows.length > 0 ? <DetailRows rows={rows} /> : null}
      {attempts.map((attempt, index) => (
        <section
          // Earlier attempts never reorder; the index is their identity.
          key={`attempt-${index}`}
          className="chat-provider-error__attempt"
        >
          <p className="chat-provider-error__attempt-title">
            {attempt.endpoint
              ? t("chat.failure.details.earlierAttemptOn", {
                  endpoint: attempt.endpoint,
                })
              : t("chat.failure.details.earlierAttempt")}
          </p>
          <DetailRows rows={providerAttemptRows(attempt)} />
        </section>
      ))}
    </details>
  );
}

interface FailureCardProps {
  readonly code: string;
  readonly detail: string;
  readonly provider: ProviderErrorDetails | null;
  /** Set when the run recovered from this failure and went on. */
  readonly recovery?: FailureRecovery | null;
}

/**
 * One failed step: a headline that says what failed and what was done (or
 * can be done), then the provider details. Only the headline sits in the
 * live region; the details stay outside it so opening them is not announced.
 */
export function FailureCard({
  code,
  detail,
  provider,
  recovery = null,
}: FailureCardProps) {
  const { t } = useI18n();
  const known = isFailureCategory(code);
  let headline: ReactNode;
  if (recovery !== null) {
    const copy = recoveredFailureCopy(code, recovery, provider);
    headline = (
      <>
        <strong className="chat-failure__title">{t(copy.title)}</strong>
        <p className="chat-failure__line">{t(copy.line)}</p>
      </>
    );
  } else if (known) {
    headline = <FailureHeadline code={code} fallbackTitle={null} />;
  } else {
    headline = (
      <>
        <code className="chat-failure__code">{code}</code>
        <p className="chat-failure__line">{detail}</p>
      </>
    );
  }
  const className =
    recovery !== null
      ? "chat-turn__error chat-turn__error--recovered"
      : "chat-turn__error";
  return (
    <div className={className}>
      <Icon name="info" size={15} />
      <div className="chat-failure">
        <div role="status">{headline}</div>
        <ProviderErrorBlock
          details={provider}
          serverDetail={known || recovery !== null ? detail : null}
        />
      </div>
    </div>
  );
}
