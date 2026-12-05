import { Badge } from "../../component/Badge";
import { Icon } from "../../component/Icon";
import type { AgentEntrySchema } from "../../generated-apis-types/schemas";
import { useI18n, type Translate } from "../../i18n";
import { isRecord, numberValue, stringValue, userText } from "../types";
import { parseCompaction, type CompactionParts } from "./compaction-parts";
import { FullTextBlock, LazyDetails } from "./ToolFullRecord";

function unescapeXmlText(value: string): string {
  return value
    .replaceAll("&lt;", "<")
    .replaceAll("&gt;", ">")
    .replaceAll("&amp;", "&");
}

/**
 * Return the unescaped text of the first `<tag>` or `<tag attr="...">`
 * element. Newer compactions label the carried request with attributes.
 */
export function tagText(content: string, tag: string): string | null {
  const close = `</${tag}>`;
  let start = content.indexOf(`<${tag}>`);
  if (start < 0) {
    start = content.indexOf(`<${tag} `);
  }
  if (start < 0) {
    return null;
  }
  const openEnd = content.indexOf(">", start);
  if (openEnd < 0) {
    return null;
  }
  const from = openEnd + 1;
  const end = content.indexOf(close, from);
  if (end < 0) {
    return null;
  }
  const text = unescapeXmlText(content.slice(from, end)).trim();
  return text.length > 0 ? text : null;
}

/**
 * Return the first and last entry id in a compaction source list.
 *
 * The range is concrete metadata only when both ends are numbers; an empty or
 * malformed list falls back to the entry count.
 */
export function entryIdRange(
  values: readonly unknown[] | null,
): { readonly first: number; readonly last: number } | null {
  if (!values || values.length === 0) {
    return null;
  }
  const first = numberValue(values[0]);
  const last = numberValue(values[values.length - 1]);
  if (first === null || last === null) {
    return null;
  }
  return { first, last };
}

function sourceMetaLabel(
  count: number,
  range: { readonly first: number; readonly last: number } | null,
  t: Translate,
  formatNumber: (value: number) => string,
): string {
  if (range === null) {
    return t(
      count === 1
        ? "chat.boundary.foldedOne"
        : "chat.boundary.foldedOther",
      { count: formatNumber(count) },
    );
  }
  if (count === 1) {
    return t("chat.boundary.entryOne", { id: formatNumber(range.first) });
  }
  return t("chat.boundary.entryRange", {
    from: formatNumber(range.first),
    to: formatNumber(range.last),
  });
}

function reasonLabel(reason: string | null, t: Translate): string | null {
  if (!reason) {
    return null;
  }
  if (reason === "manual") {
    return t("chat.boundary.manualCompaction");
  }
  if (reason === "auto_context_threshold" || reason === "provider_context_overflow") {
    return t("chat.boundary.threshold");
  }
  if (reason === "manual_clear") {
    return t("chat.boundary.manualClear");
  }
  return reason.replaceAll("_", " ");
}

const FALLBACK_REASON_KEYS = {
  not_configured: "chat.boundary.fallbackNotConfigured",
  quota: "chat.boundary.fallbackQuota",
  provider_error: "chat.boundary.fallbackProviderError",
  timeout: "chat.boundary.fallbackTimeout",
  empty: "chat.boundary.fallbackEmpty",
  nothing_to_summarize: "chat.boundary.fallbackNothing",
  too_long: "chat.boundary.fallbackTooLong",
  output_limit: "chat.boundary.fallbackOutputLimit",
  content_filter: "chat.boundary.fallbackContentFilter",
  refusal: "chat.boundary.fallbackRefusal",
  stopped: "chat.boundary.fallbackStopped",
} as const;

/** Describe who wrote the summary, honestly, including why a fallback ran. */
export function summarySourceLabel(
  data: Record<string, unknown>,
  t: Translate,
): string {
  const source = stringValue(data.summary_source);
  if (source === "agent") {
    return t("chat.boundary.sourceAgent");
  }
  if (source === "auxiliary_model") {
    const model = stringValue(data.summary_model);
    return model
      ? t("chat.boundary.sourceModelNamed", { model })
      : t("chat.boundary.sourceModel");
  }
  const fallback = stringValue(data.summary_fallback);
  if (fallback && fallback in FALLBACK_REASON_KEYS) {
    const key =
      FALLBACK_REASON_KEYS[fallback as keyof typeof FALLBACK_REASON_KEYS];
    return t("chat.boundary.sourceMechanicalBecause", { reason: t(key) });
  }
  return t("chat.boundary.sourceMechanical");
}

function TruncatedNote({
  entryId,
}: {
  readonly entryId: number | null;
}) {
  const { t, formatNumber } = useI18n();
  return (
    <span className="context-card__truncated">
      {entryId !== null
        ? t("chat.boundary.truncatedEntry", { id: formatNumber(entryId) })
        : t("chat.boundary.truncated")}
    </span>
  );
}

function RequestLog({
  parts,
  requestCount,
}: {
  readonly parts: CompactionParts;
  readonly requestCount: number;
}) {
  const { t, formatNumber } = useI18n();
  const truncatedRequests = parts.requests.filter((item) => item.truncated)
    .length;
  return (
        <details className="context-card__details">
          <summary>
            <span>
              {t("chat.boundary.requests", {
                count: formatNumber(requestCount),
              })}
              {truncatedRequests > 0
                ? ` · ${t("chat.boundary.requestsTruncated", {
                    count: formatNumber(truncatedRequests),
                  })}`
                : ""}
            </span>
            <Icon name="chevron-down" size={13} />
          </summary>
          <ol className="context-card__requests">
            {parts.requests.map((item, index) => (
              <li key={`${item.entryId ?? "n"}-${index}`}>
                <span className="context-card__request-head">
                  {item.entryId !== null
                    ? t("chat.boundary.requestEntry", {
                        n: formatNumber(item.n ?? index + 1),
                        id: formatNumber(item.entryId),
                      })
                    : t("chat.boundary.requestNumber", {
                        n: formatNumber(item.n ?? index + 1),
                      })}
                  {item.truncated ? (
                    <TruncatedNote entryId={item.entryId} />
                  ) : null}
                </span>
                <span className="context-card__request-text">{item.text}</span>
              </li>
            ))}
          </ol>
          {parts.omitted ? (
            <p className="context-card__note">
              {parts.omitted.firstEntryId !== null &&
              parts.omitted.lastEntryId !== null
                ? t("chat.boundary.requestsOmittedRange", {
                    count: formatNumber(parts.omitted.count),
                    from: formatNumber(parts.omitted.firstEntryId),
                    to: formatNumber(parts.omitted.lastEntryId),
                  })
                : t("chat.boundary.requestsOmitted", {
                    count: formatNumber(parts.omitted.count),
                  })}
            </p>
          ) : null}
        </details>
  );
}

function CompactionCard({ entry }: { readonly entry: AgentEntrySchema }) {
  const { t, formatNumber } = useI18n();
  const data = isRecord(entry.data) ? entry.data : {};
  const auto = data.auto === true;
  const reason = reasonLabel(stringValue(data.reason), t);
  const summaryChars = numberValue(data.summary_chars);
  const sourceIds = Array.isArray(data.source_entry_ids)
    ? data.source_entry_ids
    : null;
  const sourceCount = sourceIds ? sourceIds.length : null;
  const sourceRange = entryIdRange(sourceIds);
  const lastUserEntryId = numberValue(data.last_user_entry_id);
  const sourceMeta =
    sourceCount !== null
      ? sourceMetaLabel(sourceCount, sourceRange, t, formatNumber)
      : null;
  const raw = userText(entry);
  const parts = parseCompaction(raw);
  const latest = parts.latest;
  const latestEntryId = latest?.entryId ?? lastUserEntryId;
  const lastUserLabel =
    latestEntryId !== null
      ? t("chat.boundary.lastUserInputEntry", {
          id: formatNumber(latestEntryId),
        })
      : t("chat.boundary.lastUserInput");
  const summaryTruncated =
    data.summary_truncated === true || parts.summaryTruncated;
  // A model summary longer than the display target: the card shows the
  // display summary the model saw; the full summary is stored in parts.
  const isDisplaySummary = data.summary_view === "display_summary";
  const fullPartIds = Array.isArray(data.full_summary_part_ids)
    ? data.full_summary_part_ids.filter(
        (value): value is number => typeof value === "number",
      )
    : [];
  const fullSummaryChars = numberValue(data.full_summary_chars);
  const summaryLabel = isDisplaySummary
    ? t("chat.boundary.displaySummary")
    : t("chat.boundary.summary");

  return (
    <article className="context-card context-card--compaction">
      <header className="context-card__head">
        <span className="context-card__seal" aria-hidden="true">
          <Icon name="layers" size={15} />
        </span>
        <div className="context-card__copy">
          <p className="context-card__eyebrow">
            {t("chat.boundary.eyebrow", { id: entry.id })}
          </p>
          <h3>
            {auto
              ? t("chat.boundary.autoCompacted")
              : t("chat.boundary.compacted")}
          </h3>
        </div>
        {auto ? <Badge tone="ochre">{t("chat.boundary.auto")}</Badge> : null}
      </header>

      <p className="context-card__lead">
        {auto
          ? t("chat.boundary.compactLeadAuto")
          : t("chat.boundary.compactLead")}
      </p>

      <p className="context-card__meta">
        {reason ? <span>{reason}</span> : null}
        {sourceMeta !== null ? <span>{sourceMeta}</span> : null}
        {summaryChars !== null ? (
          <span>
            {t("chat.boundary.summaryChars", {
              count: formatNumber(summaryChars),
            })}
          </span>
        ) : null}
        <span>{summarySourceLabel(data, t)}</span>
        {fullPartIds.length > 0 && fullSummaryChars !== null ? (
          <span>
            {t("chat.boundary.displaySummaryShortened", {
              count: formatNumber(fullSummaryChars),
              ids: fullPartIds
                .map((value) => `#${formatNumber(value)}`)
                .join(", "),
            })}
          </span>
        ) : null}
      </p>

      {latest ? (
        <div className="context-card__block">
          <p className="context-card__label">
            {lastUserLabel}
            {latest.truncated ? <TruncatedNote entryId={latestEntryId} /> : null}
          </p>
          <p className="context-card__last">{latest.text}</p>
        </div>
      ) : null}

      {parts.requestCount !== null ? (
        <RequestLog parts={parts} requestCount={parts.requestCount} />
      ) : null}

      {parts.summary !== null ? (
        <LazyDetails
          className="context-card__details"
          summary={
            <>
              <span>
                {summaryLabel}
                {summaryTruncated ? ` · ${t("chat.boundary.truncated")}` : ""}
              </span>
              <Icon name="chevron-down" size={13} />
            </>
          }
        >
          {() => (
            <FullTextBlock
              text={parts.summary ?? ""}
              label={summaryLabel}
              copyLabel={t("chat.boundary.copySummary")}
            />
          )}
        </LazyDetails>
      ) : (
        <p className="context-card__fallback">
          {t("chat.boundary.summaryFallback")}
        </p>
      )}

      <LazyDetails
        className="context-card__details"
        summary={
          <>
            <span>
              {t("chat.boundary.modelSees", {
                count: formatNumber(raw.length),
              })}
            </span>
            <Icon name="chevron-down" size={13} />
          </>
        }
      >
        {() => (
          <FullTextBlock
            text={raw}
            label={t("chat.boundary.modelSees", {
              count: formatNumber(raw.length),
            })}
            copyLabel={t("chat.boundary.copyModelSees")}
          />
        )}
      </LazyDetails>
    </article>
  );
}

function ResetCard({ entry }: { readonly entry: AgentEntrySchema }) {
  const { t } = useI18n();
  const data = isRecord(entry.data) ? entry.data : {};
  const reason = reasonLabel(stringValue(data.reason), t);

  return (
    <article className="context-card context-card--reset">
      <header className="context-card__head">
        <span className="context-card__seal" aria-hidden="true">
          <Icon name="archive" size={15} />
        </span>
        <div className="context-card__copy">
          <p className="context-card__eyebrow">
            {t("chat.boundary.eyebrow", { id: entry.id })}
          </p>
          <h3>{t("chat.boundary.cleared")}</h3>
        </div>
        {reason ? <Badge tone="ochre">{reason}</Badge> : null}
      </header>

      <p className="context-card__lead">{t("chat.boundary.resetLead")}</p>
      <p className="context-card__note">{t("chat.boundary.resetNote")}</p>
    </article>
  );
}

/** A visible boundary where the active model context restarts. */
export function ContextBoundaryCard({
  entry,
}: {
  readonly entry: AgentEntrySchema;
}) {
  if (entry.kind === "pi.compaction") {
    return <CompactionCard entry={entry} />;
  }
  if (entry.kind === "pi.reset") {
    return <ResetCard entry={entry} />;
  }
  return null;
}
