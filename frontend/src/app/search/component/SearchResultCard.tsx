import { useId, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { Link } from "react-router-dom";

import { parentPath } from "../../../lib/format";
import { highlightTerms, snippetAround } from "../../../lib/highlight";
import { libraryFileUrl, librarySharedUrl } from "../../../lib/library-url";
import { Badge } from "../../component/Badge";
import { Button, ButtonLink } from "../../component/Button";
import { Icon } from "../../component/Icon";
import { MemoryReferenceCopy } from "../../component/memory/MemoryReferenceCopy";
import { useGetSummary } from "../../generated-apis-types/memories/memories";
import type {
  FileSearchResultSchema,
  HistorySearchResultSchema,
  MemorySearchResultSchema,
  SummarySearchResultSchema,
} from "../../generated-apis-types/schemas";
import { useI18n, type Translate } from "../../i18n";
import {
  libraryMemoryUrl,
} from "../../../lib/library-url";
import {
  shouldReturnFocus,
  summaryCardText,
  summaryLoadState,
  summaryQueryOptions,
} from "./summary-card";
import { SummaryLoadStatus } from "./SummaryLoadStatus";

const SNIPPET_LIMIT = 380;

type MatchSource = FileSearchResultSchema["matched_by"][number];
type ResultTone = "file" | "memory" | "summary" | "history";

interface CardProps<T> {
  readonly result: T;
  readonly query: string;
  readonly rank: number;
}

function rankLabel(rank: number): string {
  return String(rank).padStart(2, "0");
}

function memoryStatusLabel(status: string, t: Translate): string {
  if (status === "active") {
    return t("insights.search.card.statusActive");
  }
  if (status === "deprecated") {
    return t("insights.search.card.statusDeprecated");
  }
  return status;
}

function libraryHref(fileId: number, chunk: number): string {
  return libraryFileUrl(fileId, "files", { chunk });
}

function MatchedByBadges({ matchedBy }: { readonly matchedBy: readonly MatchSource[] }) {
  const { t } = useI18n();
  if (matchedBy.length === 0) {
    return null;
  }
  return (
    <span className="search-result__badges" aria-label={t("insights.search.card.matchedBy")}>
      {matchedBy.map((source) => (
        <Badge key={source} tone={source === "text" ? "moss" : "ochre"}>
          {t(
            source === "text"
              ? "insights.search.card.matchedText"
              : "insights.search.card.matchedVector",
          )}
        </Badge>
      ))}
    </span>
  );
}

function FusedScore({ value }: { readonly value: number }) {
  const { t } = useI18n();
  const score = value.toFixed(6);
  return (
    <span
      className="search-result__score"
      title={t("insights.search.card.fusedTitle")}
      aria-label={t("insights.search.card.fusedLabel", { score })}
    >
      <span>{t("insights.search.card.fused")}</span>
      <strong>{score}</strong>
    </span>
  );
}

function CardFrame({
  tone,
  rank,
  children,
}: {
  readonly tone: ResultTone;
  readonly rank: number;
  readonly children: ReactNode;
}) {
  const { t } = useI18n();
  return (
    <article className={`search-result search-result--${tone}`}>
      <span className="search-result__rank">
        <span className="visually-hidden">{t("insights.search.card.rank")} </span>
        {rankLabel(rank)}
      </span>
      <div className="search-result__body">{children}</div>
    </article>
  );
}

/**
 * A file chunk with a pointer into the Library preview modal. A chunk of a
 * file another account shared with this one is marked shared, names its
 * owner, and opens the Shared with me browser at the file's folder instead.
 */
export function FileResultCard({ result, query, rank }: CardProps<FileSearchResultSchema>) {
  const { t, formatDateTime } = useI18n();
  const shared = result.shared ?? null;
  const href = shared
    ? librarySharedUrl(shared.share_id, parentPath(shared.path))
    : libraryHref(result.file_id, result.chunk);

  return (
    <CardFrame tone="file" rank={rank}>
      <div className="search-result__top">
        <div className="search-result__identity">
          <span className="search-result__label">
            <Icon name="file" size={15} className="search-result__kind-icon" />
            <Link className="search-result__path" to={href}>
              {result.raw_file_path}
            </Link>
            <Badge>
              {t("insights.search.card.chunk", {
                chunk: String(result.chunk),
              })}
            </Badge>
            {!result.is_current ? (
              <Badge tone="ochre">{t("insights.search.card.history")}</Badge>
            ) : null}
            {shared ? <Badge tone="moss">{t("insights.search.card.sharedBadge")}</Badge> : null}
          </span>
          <span className="search-result__meta">
            {shared ? (
              <span>
                {t("insights.search.card.sharedBy", {
                  owner: shared.owner.display_name || shared.owner.username,
                })}
              </span>
            ) : null}
            <span>
              {t("insights.search.card.updated")}{" "}
              <time dateTime={result.update_time}>
                {formatDateTime(result.update_time)}
              </time>
            </span>
          </span>
        </div>
        <div className="search-result__side">
          <MatchedByBadges matchedBy={result.matched_by} />
          <FusedScore value={result.score} />
        </div>
      </div>

      <p className="search-result__snippet">
        {highlightTerms(snippetAround(result.content, query, SNIPPET_LIMIT), query)}
      </p>

      <div className="search-result__foot">
        <ButtonLink to={href} variant="secondary" size="sm">
          {shared ? t("insights.search.card.openShared") : t("insights.search.card.openLibrary")}
          <Icon name="arrow-up-right" size={14} />
        </ButtonLink>
      </div>
    </CardFrame>
  );
}

/**
 * One window of a memory, with its status and a link to the whole memory in
 * the reader. Several windows of one memory may appear as separate results.
 */
export function MemoryResultCard({ result, query, rank }: CardProps<MemorySearchResultSchema>) {
  const { t, formatDateTime } = useI18n();
  const href = libraryMemoryUrl(result.memory_id);

  return (
    <CardFrame tone="memory" rank={rank}>
      <div className="search-result__top">
        <div className="search-result__identity">
          <span className="search-result__label">
            <Icon name="memory" size={15} className="search-result__kind-icon" />
            <Link className="search-result__path" to={href}>
              {t("insights.search.card.memory", {
                id: String(result.memory_id),
              })}
            </Link>
            <MemoryReferenceCopy memoryId={result.memory_id} />
            <Badge>
              {t("insights.search.card.window", {
                chunk: String(result.chunk),
              })}
            </Badge>
            <Badge tone={result.status === "active" ? "moss" : "ochre"} dot>
              {memoryStatusLabel(result.status, t)}
            </Badge>
          </span>
          <span className="search-result__meta">
            <span>
              {t("insights.search.card.recorded")}{" "}
              <time dateTime={result.update_time}>
                {formatDateTime(result.update_time)}
              </time>
            </span>
          </span>
        </div>
        <div className="search-result__side">
          <MatchedByBadges matchedBy={result.matched_by} />
          <FusedScore value={result.score} />
        </div>
      </div>

      <p className="search-result__snippet">
        {highlightTerms(snippetAround(result.content, query, SNIPPET_LIMIT), query)}
      </p>

      <div className="search-result__foot">
        <ButtonLink to={href} variant="secondary" size="sm">
          {t("insights.search.card.traceMemory")}
          <Icon name="arrow-right" size={14} />
        </ButtonLink>
      </div>
    </CardFrame>
  );
}

/**
 * One raw conversation window. The stable entry id is enough for the agent to
 * expand the message with its `history_message` tool; the human search page
 * deliberately shows only the bounded excerpt.
 */
export function HistoryResultCard({
  result,
  query,
  rank,
}: CardProps<HistorySearchResultSchema>) {
  const { t } = useI18n();

  return (
    <CardFrame tone="history" rank={rank}>
      <div className="search-result__top">
        <div className="search-result__identity">
          <span className="search-result__label">
            <Icon name="history" size={15} className="search-result__kind-icon" />
            <span className="search-result__path search-result__path--static">
              {t("insights.search.card.historyMessage", {
                id: String(result.entry_id),
              })}
            </span>
            <Badge>
              {t("insights.search.card.window", {
                chunk: String(result.chunk),
              })}
            </Badge>
          </span>
        </div>
        <div className="search-result__side">
          <MatchedByBadges matchedBy={result.matched_by} />
          <FusedScore value={result.score} />
        </div>
      </div>

      <p className="search-result__snippet">
        {highlightTerms(snippetAround(result.content, query, SNIPPET_LIMIT), query)}
      </p>
    </CardFrame>
  );
}

/**
 * One window of a periodic summary (a compressed view of many memories), with
 * its covered period and themes. Several windows of one summary may appear.
 * Expanding the card loads the whole summary (``GET /summaries/{id}``) in place.
 */
export function SummaryResultCard({
  result,
  query,
  rank,
}: CardProps<SummarySearchResultSchema>) {
  const { t, formatDate } = useI18n();
  const [expanded, setExpanded] = useState(false);
  const contentId = useId();
  const whole = useGetSummary(result.memory_summary_id, summaryQueryOptions(expanded));
  const shown = summaryCardText(result.content, whole.data?.content, expanded);
  const [retrying, setRetrying] = useState(false);
  const loadState = summaryLoadState(expanded, whole, retrying);
  const retry = () => {
    setRetrying(true);
    void whole.refetch().finally(() => setRetrying(false));
  };
  const footRef = useRef<HTMLDivElement>(null);
  const previousLoadState = useRef(loadState);
  useLayoutEffect(() => {
    const active = document.activeElement;
    const focusLost = active === null || active === document.body;
    if (shouldReturnFocus(previousLoadState.current, loadState, focusLost)) {
      footRef.current?.querySelector("button")?.focus();
    }
    previousLoadState.current = loadState;
  }, [loadState]);
  const body = shown.isWhole ? shown.text : snippetAround(shown.text, query, SNIPPET_LIMIT);

  return (
    <CardFrame tone="summary" rank={rank}>
      <div className="search-result__top">
        <div className="search-result__identity">
          <span className="search-result__label">
            <Icon name="layers" size={15} className="search-result__kind-icon" />
            <span className="search-result__path search-result__path--static">
              {t("insights.search.card.summary", {
                id: String(result.memory_summary_id),
              })}
            </span>
            <Badge>
              {t("insights.search.card.window", {
                chunk: String(result.chunk),
              })}
            </Badge>
          </span>
          <span className="search-result__meta">
            <span>
              {t("insights.search.card.period", {
                start: formatDate(result.period_start),
                end: formatDate(result.period_end),
              })}
            </span>
          </span>
        </div>
        <div className="search-result__side">
          <MatchedByBadges matchedBy={result.matched_by} />
          <FusedScore value={result.score} />
        </div>
      </div>

      <p
        id={contentId}
        className={
          shown.isWhole
            ? "search-result__snippet search-result__snippet--full"
            : "search-result__snippet"
        }
      >
        {highlightTerms(body, query)}
      </p>

      <SummaryLoadStatus state={loadState} onRetry={retry} />

      {result.themes.length > 0 ? (
        <p
          className="search-result__themes"
          aria-label={t("insights.search.card.themes")}
        >
          {result.themes.map((theme, index) => (
            <span key={`${theme}-${index}`}>#{theme}</span>
          ))}
        </p>
      ) : null}

      <div ref={footRef} className="search-result__foot">
        <Button
          type="button"
          variant="ghost"
          size="sm"
          aria-expanded={expanded}
          aria-controls={contentId}
          onClick={() => setExpanded((current) => !current)}
        >
          {expanded
            ? t("insights.search.card.collapse")
            : t("insights.search.card.readFull")}
          <Icon name={expanded ? "chevron-down" : "chevron-right"} size={14} />
        </Button>
      </div>
    </CardFrame>
  );
}
