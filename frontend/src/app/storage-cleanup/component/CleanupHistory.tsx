import { Badge } from "../../component/Badge";
import type { StorageCleanupRunSchema } from "../../generated-apis-types/schemas";
import { useI18n } from "../../i18n";
import type { BadgeTone } from "../../type/ui";
import { formatBytes } from "../../../lib/format";
import { affectedAccounts } from "../cleanup-rules";

const STATUS_TONE: Record<StorageCleanupRunSchema["status"], BadgeTone> = {
  queued: "neutral",
  running: "ochre",
  completed: "moss",
  failed: "vermilion",
};

/** The audit history: who ran which cleanup, when, and what each account lost. */
export function CleanupHistory({
  runs,
  optionsLabel,
  targetLabel,
}: {
  readonly runs: readonly StorageCleanupRunSchema[];
  readonly optionsLabel: (run: StorageCleanupRunSchema) => string;
  readonly targetLabel: (run: StorageCleanupRunSchema) => string;
}) {
  const { t, formatNumber, formatDateTime, formatRelative } = useI18n();
  if (runs.length === 0) {
    return <p className="cleanup-history__empty">{t("trash.admin.history.empty")}</p>;
  }
  return (
    <ol className="cleanup-history">
      {runs.map((run) => {
        const results = affectedAccounts(run.results);
        return (
          <li key={run.id} className="cleanup-history__item">
            <details>
              <summary className="cleanup-history__summary">
                <span className="cleanup-history__title">
                  <strong>{t(`trash.admin.actions.${run.action}`)}</strong>
                  <span className="cleanup-history__muted">
                    {targetLabel(run)} · {optionsLabel(run)}
                  </span>
                </span>
                <span className="cleanup-history__facts">
                  <Badge tone={STATUS_TONE[run.status]}>
                    {t(`trash.admin.history.status.${run.status}`)}
                  </Badge>
                  <span>
                    {t("trash.admin.history.result", {
                      items: formatNumber(run.items_deleted),
                      size: formatBytes(run.bytes_deleted),
                    })}
                  </span>
                  <span className="cleanup-history__muted">
                    {t("trash.admin.history.by", { username: run.requested_by_username })}
                  </span>
                  <time
                    className="cleanup-history__muted"
                    dateTime={run.created_at}
                    title={formatDateTime(run.created_at)}
                  >
                    {formatRelative(run.created_at)}
                  </time>
                </span>
              </summary>
              <div className="cleanup-history__details">
                <p className="eyebrow">{t("trash.admin.history.details")}</p>
                {results.length === 0 ? (
                  <p className="cleanup-history__muted">{t("trash.admin.history.noAccounts")}</p>
                ) : (
                  <ul>
                    {results.map((row) => (
                      <li key={row.user_id}>
                        <span>@{row.username}</span>
                        <span className="cleanup-history__muted">
                          {t("trash.admin.history.accountResult", {
                            items: formatNumber(row.items),
                            files: formatNumber(row.files),
                            size: formatBytes(row.bytes),
                          })}
                          {(row.skipped ?? 0) > 0
                            ? ` · ${t("trash.admin.history.skipped", {
                                count: formatNumber(row.skipped ?? 0),
                              })}`
                            : ""}
                        </span>
                      </li>
                    ))}
                  </ul>
                )}
              </div>
            </details>
          </li>
        );
      })}
    </ol>
  );
}
