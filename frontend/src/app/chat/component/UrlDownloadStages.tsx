import { Icon } from "../../component/Icon";
import { useI18n } from "../../i18n";
import {
  downloadStage,
  ingestStages,
  stageCount,
  type IngestState,
  type StageView,
} from "../url-download-ingest";

interface UrlDownloadStagesProps {
  readonly ingest: IngestState;
  /** Bytes saved, shown beside the finished Download stage. */
  readonly bytesDone: number;
  readonly name: string;
  readonly stale: boolean;
}

/**
 * Download, Understand content, and Index as three bars in the Library ingest
 * meter's style. Each bar is determinate once its chunk count is known.
 */
export function UrlDownloadStages({ ingest, bytesDone, name, stale }: UrlDownloadStagesProps) {
  const { t } = useI18n();
  const stages = [downloadStage(), ...ingestStages(ingest)];
  return (
    <ul
      className="url-download__stages"
      aria-label={t("chat.urlDownload.stages.listAria", { name })}
    >
      {stages.map((stage) => (
        <li key={stage.id}>
          <StageBar stage={stage} bytesDone={bytesDone} name={name} stale={stale} />
        </li>
      ))}
    </ul>
  );
}

function stageClass(stage: StageView, stale: boolean): string {
  return [
    "url-download__meter",
    "url-download__stage-row",
    stage.indeterminate ? "is-indeterminate is-indexing" : null,
    stage.status === "done" ? "is-stage-done" : null,
    stage.status === "skipped" || stage.status === "pending" ? "is-stage-idle" : null,
    stale ? "is-stale" : null,
  ]
    .filter(Boolean)
    .join(" ");
}

function StageBar({
  stage,
  bytesDone,
  name,
  stale,
}: {
  readonly stage: StageView;
  readonly bytesDone: number;
  readonly name: string;
  readonly stale: boolean;
}) {
  const { t, formatBytes, formatNumber } = useI18n();
  const label = t(stage.labelKey);
  const counts = stageCount(stage);
  let detail: string | null = null;
  if (stage.id === "download") {
    detail = formatBytes(bytesDone);
  } else if (stage.status === "skipped") {
    detail = t("chat.urlDownload.stages.skipped");
  } else if (counts) {
    detail = t("chat.urlDownload.stages.count", {
      done: formatNumber(counts.done),
      total: formatNumber(counts.total),
    });
  }
  const fill = stage.indeterminate || stage.status === "skipped" ? null : (stage.percent ?? 0);
  return (
    <div className={stageClass(stage, stale)}>
      <div className="url-download__meter-head">
        <span className="url-download__stage">
          {stage.status === "done" ? <Icon name="check" size={10} /> : null} {label}
        </span>
        {detail ? <span className="url-download__percent">{detail}</span> : null}
      </div>
      <div
        className="url-download__track"
        role="progressbar"
        aria-label={t("chat.urlDownload.stages.stageAria", { stage: label, name })}
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={stage.indeterminate || stage.status === "skipped" ? undefined : (stage.percent ?? 0)}
        aria-valuetext={detail ?? t("chat.urlDownload.stages.waiting")}
      >
        <span className="url-download__fill" style={fill === null ? undefined : { width: `${fill}%` }} />
      </div>
    </div>
  );
}
