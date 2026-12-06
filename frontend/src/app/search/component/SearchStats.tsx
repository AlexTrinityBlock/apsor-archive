import type { SearchStatsSchema } from "../../generated-apis-types/schemas";
import { Badge } from "../../component/Badge";
import { Panel } from "../../component/Panel";
import { StatCard } from "../../component/StatCard";
import { useI18n } from "../../i18n";

interface SearchStatsProps {
  readonly stats: SearchStatsSchema;
  readonly elapsedMs: number;
}

/**
 * Honest retrieval diagnostics: candidates recalled by meaning, how many of
 * them also share query words, the corpus size that was scanned, and the server-reported elapsed time.
 */
export function SearchStats({ stats, elapsedMs }: SearchStatsProps) {
  const { t, formatNumber } = useI18n();

  return (
    <Panel
      eyebrow={t("insights.search.stats.eyebrow")}
      title={t("insights.search.stats.title")}
      className="search-diagnostics"
      action={
        <div className="search-diagnostics__badges">
          <Badge tone="ochre">{t("insights.search.stats.rrf")}</Badge>
        </div>
      }
    >
      {stats.vector_candidates === 0 ? (
        <p className="search-fusion__note">{t("insights.search.stats.noCandidates")}</p>
      ) : null}

      <div className="search-metrics">
        <StatCard
          label={t("insights.search.stats.vectorCandidates")}
          value={formatNumber(stats.vector_candidates)}
          note={t("insights.search.stats.vectorCandidatesNote")}
          accent="ochre"
        />
        <StatCard
          label={t("insights.search.stats.textCandidates")}
          value={t("insights.search.stats.textOfVector", {
            text: formatNumber(stats.text_candidates),
            vector: formatNumber(stats.vector_candidates),
          })}
          note={t("insights.search.stats.textCandidatesNote")}
          accent="moss"
        />
        <StatCard
          label={t("insights.search.stats.chunksScanned")}
          value={formatNumber(stats.chunks_scanned)}
          note={t("insights.search.stats.chunksScannedNote")}
          accent="ink"
        />
        <StatCard
          label={t("insights.search.stats.historyWindows")}
          value={formatNumber(stats.history_selected ?? 0)}
          note={t("insights.search.stats.historyWindowsNote")}
          accent="ink"
        />
        <StatCard
          label={t("insights.search.stats.elapsed")}
          value={`${formatNumber(elapsedMs)} ms`}
          note={t("insights.search.stats.elapsedNote")}
          accent="ink"
        />
      </div>

      <p className="search-diagnostics__note">
        {t("insights.search.stats.note")} {t("insights.search.stats.historyNote")}
      </p>

      {stats.terms.length > 0 ? (
        <div className="search-diagnostics__terms">
          <span className="mono-label">{t("insights.search.stats.textTerms")}</span>
          {stats.terms.map((term, index) => (
            <span key={`${term}-${index}`} className="badge badge--neutral">
              {term}
            </span>
          ))}
        </div>
      ) : null}
    </Panel>
  );
}
