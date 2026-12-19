import type { UrlDownloadSchema } from "../generated-apis-types/schemas";
import type { TranslationKey } from "../i18n";

/**
 * The three stages of the download card once the bytes are saved: Download,
 * Understand content (contextual retrieval), and Index (embedding). Pure rules
 * from the row's `ingest` object to what each bar shows.
 */

export type IngestState = NonNullable<UrlDownloadSchema["ingest"]>;

export type StageId = "download" | "understand" | "index";

/** `pending` waits its turn, `skipped` does not run, `done` is complete. */
export type StageStatus = "pending" | "active" | "done" | "skipped";

export interface StageView {
  readonly id: StageId;
  readonly status: StageStatus;
  readonly labelKey: TranslationKey;
  /** Chunks finished; `null` for the download stage and unknown counts. */
  readonly done: number | null;
  readonly total: number | null;
  /** Whole percent for a determinate bar; `null` is indeterminate or empty. */
  readonly percent: number | null;
  /** Running with no count yet: the bar slides. */
  readonly indeterminate: boolean;
}

const LABEL_KEYS: Readonly<Record<StageId, TranslationKey>> = {
  download: "chat.urlDownload.stages.download",
  understand: "chat.urlDownload.stages.understand",
  index: "chat.urlDownload.stages.index",
};

/** Whole percent of `done / total`, floored; 100 only when every chunk is in. */
export function chunkPercent(done: number | null, total: number | null): number | null {
  if (done === null || total === null || total <= 0) {
    return null;
  }
  if (done >= total) {
    return 100;
  }
  return Math.max(0, Math.min(99, Math.floor((done / total) * 100)));
}

const AFTER_UNDERSTAND: readonly IngestState["stage"][] = ["embedding", "finishing", "done"];
const AFTER_INDEX: readonly IngestState["stage"][] = ["finishing", "done"];

function chunkStage(
  id: StageId,
  status: StageStatus,
  done: number | null,
  total: number | null,
): StageView {
  const count = status === "done" && total !== null ? total : done;
  const measured = status === "active" ? chunkPercent(done, total) : null;
  const percent = status === "done" ? 100 : measured;
  return {
    id,
    status,
    labelKey: LABEL_KEYS[id],
    done: status === "skipped" ? null : count,
    total: status === "skipped" ? null : total,
    percent,
    indeterminate: status === "active" && percent === null,
  };
}

/**
 * The two ingest stages after Download. A stage that does not run is
 * `skipped`; before the chunk count is known the running stage is
 * indeterminate; a failed ingest freezes the stage where it stopped.
 */
export function ingestStages(ingest: IngestState): readonly StageView[] {
  const total = ingest.chunks_total;
  const failed = ingest.stage === "failed";
  const skipped = ingest.context_skipped;

  let understand: StageStatus;
  if (skipped) {
    understand = "skipped";
  } else if (AFTER_UNDERSTAND.includes(ingest.stage)) {
    understand = "done";
  } else if (failed) {
    understand = ingest.contextualized !== null && ingest.contextualized > 0 ? "active" : "pending";
  } else if (ingest.stage === "contextualizing" || ingest.stage === "chunking") {
    understand = "active";
  } else {
    understand = "pending";
  }

  let index: StageStatus;
  if (AFTER_INDEX.includes(ingest.stage)) {
    index = "done";
  } else if (ingest.stage === "embedding") {
    index = "active";
  } else if (failed && ingest.embedded !== null && ingest.embedded > 0) {
    index = "active";
  } else {
    index = "pending";
  }

  return [
    chunkStage("understand", understand, ingest.contextualized, total),
    chunkStage("index", index, ingest.embedded, total),
  ];
}

/** The Download stage: always complete once the card shows the others. */
export function downloadStage(): StageView {
  return {
    id: "download",
    status: "done",
    labelKey: LABEL_KEYS.download,
    done: null,
    total: null,
    percent: 100,
    indeterminate: false,
  };
}

/** The count text of a chunk stage, or `null` when there is nothing to count yet. */
export function stageCount(view: StageView): { readonly done: number; readonly total: number } | null {
  return view.done !== null && view.total !== null ? { done: view.done, total: view.total } : null;
}
