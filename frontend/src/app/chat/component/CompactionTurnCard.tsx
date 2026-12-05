import { useId, useState, type ReactNode } from "react";

import { Badge } from "../../component/Badge";
import { CopyButton } from "../../component/CopyButton";
import { Icon } from "../../component/Icon";
import { useI18n, type Translate, type TranslationKey } from "../../i18n";
import type { TimelineCompaction } from "../timeline";
import { assistantText, isRecord, numberValue, userText } from "../types";
import { parseCompaction } from "./compaction-parts";
import { MarkdownBody } from "./MarkdownBody";
import { FullTextBlock, LazyDetails } from "./ToolFullRecord";

export type CompactionCardState = "running" | "done" | "failed";

/** What the card shows, from the stored turn or from the live stream. */
export interface CompactionCardModel {
  readonly state: CompactionCardState;
  readonly auto: boolean;
  readonly fallbackReason: string | null;
  readonly steps: number | null;
  readonly memories: number | null;
  readonly notes: number | null;
  readonly folded: number | null;
  readonly createdAt: string | null;
  /** The display summary the model reads next (or the note as it streams). */
  readonly handoff: string | null;
  /** The whole note, when the display summary is a shortened version. */
  readonly fullHandoff: string | null;
  /** The request the agent received. */
  readonly prompt: string | null;
  /** A fell-back boundary's text: the previous summary and recent turns. */
  readonly fallbackSummary: string | null;
  /** Exactly what the model receives from the boundary. */
  readonly modelSees: string | null;
  /** The live step line, while running. */
  readonly liveLine: string | null;
}

const REASON_KEYS = {
  timeout: "chat.compaction.reasonTimeout",
  provider_error: "chat.compaction.reasonProvider",
  empty: "chat.compaction.reasonEmpty",
  stopped: "chat.compaction.reasonStopped",
  quota: "chat.compaction.reasonQuota",
  too_long: "chat.compaction.reasonTooLong",
} as const;

const TITLE_KEYS: Readonly<Record<CompactionCardState, TranslationKey>> = {
  running: "chat.compaction.running",
  done: "chat.compaction.done",
  failed: "chat.compaction.failed",
};

/** Name why the handoff note could not be finished, in the reader's words. */
export function compactionReasonLabel(
  reason: string | null,
  t: Translate,
): string {
  if (reason !== null && reason in REASON_KEYS) {
    return t(REASON_KEYS[reason as keyof typeof REASON_KEYS]);
  }
  return t("chat.compaction.reasonEmpty");
}

const ACTION_KEYS: Readonly<Record<string, TranslationKey>> = {
  save_memory: "chat.compaction.actionMemory",
  text_edit: "chat.compaction.actionNote",
  history_message: "chat.compaction.actionSearch",
  search_knowledge: "chat.compaction.actionSearch",
};

/** The live action for the running tool, or the note itself. */
export function compactionActionKey(toolName: string | null): TranslationKey {
  if (toolName !== null && toolName in ACTION_KEYS) {
    return ACTION_KEYS[toolName];
  }
  return "chat.compaction.actionHandoff";
}

type CountBase =
  | "chat.compaction.steps"
  | "chat.compaction.memories"
  | "chat.compaction.notes"
  | "chat.compaction.folded";

function plural(
  t: Translate,
  base: CountBase,
  count: number,
  formatNumber: (value: number) => string,
): string {
  const key = `${base}${count === 1 ? "One" : "Other"}` as TranslationKey;
  return t(key, { count: formatNumber(count) });
}

function storedStepCount(item: TimelineCompaction): number | null {
  const total = item.steps.length + (item.handoff ? 1 : 0);
  return total > 0 ? total : null;
}

/** Build the card model of a stored compaction turn. */
export function compactionModelFromTimeline(
  item: TimelineCompaction,
): CompactionCardModel {
  const boundary = item.boundary;
  const data = boundary && isRecord(boundary.data) ? boundary.data : {};
  const raw = boundary ? userText(boundary) : null;
  const summary = raw ? parseCompaction(raw).summary : null;
  const firstRequest = item.requests.at(0) ?? null;
  const requestData =
    firstRequest && isRecord(firstRequest.data) ? firstRequest.data : {};
  const handoffText = item.handoff ? assistantText(item.handoff) : null;
  const shortened =
    data.summary_view === "display_summary" &&
    data.display_summary_condensed === true;
  const done = item.state === "done";
  return {
    state: item.state,
    auto: (data.auto ?? requestData.auto) === true,
    fallbackReason: item.fallbackReason,
    steps: numberValue(data.compaction_steps) ?? storedStepCount(item),
    memories: numberValue(data.compaction_memories_saved),
    notes: numberValue(data.compaction_notes_written),
    folded: numberValue(data.folded_turns),
    createdAt: (boundary ?? firstRequest)?.created_at ?? null,
    handoff: done ? (summary ?? handoffText) : null,
    fullHandoff: done && shortened ? handoffText : null,
    prompt: firstRequest ? userText(firstRequest) : null,
    fallbackSummary: done ? null : summary,
    modelSees: raw,
    liveLine: null,
  };
}

function metaItems(
  model: CompactionCardModel,
  t: Translate,
  formatNumber: (value: number) => string,
  formatDateTime: (value: string) => string,
): string[] {
  if (model.state === "running") {
    return model.liveLine ? [model.liveLine] : [];
  }
  const meta: string[] = [];
  if (model.state === "failed") {
    meta.push(t("chat.compaction.failedMeta"));
  } else {
    const counts: readonly [CountBase, number | null][] = [
      ["chat.compaction.steps", model.steps],
      ["chat.compaction.memories", model.memories],
      ["chat.compaction.notes", model.notes],
      ["chat.compaction.folded", model.folded],
    ];
    for (const [base, count] of counts) {
      if (count !== null && count > 0) {
        meta.push(plural(t, base, count, formatNumber));
      }
    }
  }
  if (model.createdAt) {
    meta.push(formatDateTime(model.createdAt));
  }
  return meta;
}

function StateBadge({ model }: { readonly model: CompactionCardModel }) {
  const { t } = useI18n();
  if (model.state === "failed") {
    return <Badge tone="ochre">{t("chat.compaction.fellBack")}</Badge>;
  }
  if (model.auto) {
    return <Badge tone="ochre">{t("chat.compaction.auto")}</Badge>;
  }
  return null;
}

function Header({
  model,
  expanded,
  bodyId,
  onToggle,
}: {
  readonly model: CompactionCardModel;
  readonly expanded: boolean;
  readonly bodyId: string;
  readonly onToggle: () => void;
}) {
  const { t, formatNumber, formatDateTime } = useI18n();
  const meta = metaItems(model, t, formatNumber, formatDateTime);
  return (
    <button
      type="button"
      className="context-card__head compaction-card__toggle"
      aria-expanded={expanded}
      aria-controls={bodyId}
      title={t("chat.compaction.toggle")}
      onClick={onToggle}
    >
      <span className="context-card__seal" aria-hidden="true">
        <Icon name="layers" size={15} />
      </span>
      <span className="context-card__copy">
        <span className="compaction-card__title">
          {t(TITLE_KEYS[model.state])}
          {model.state === "running" ? (
            <span className="chat-pulse" aria-hidden="true" />
          ) : null}
        </span>
        {meta.length > 0 ? (
          <span className="context-card__meta">
            {meta.map((item) => (
              <span key={item}>{item}</span>
            ))}
          </span>
        ) : null}
      </span>
      <StateBadge model={model} />
      <Icon name="chevron-down" size={13} />
    </button>
  );
}

/** A collapsed raw text with its own copy control. */
function TextDetails({
  label,
  text,
  copyLabel,
}: {
  readonly label: string;
  readonly text: string;
  readonly copyLabel: string;
}) {
  return (
    <LazyDetails
      className="context-card__details"
      summary={
        <>
          <span>{label}</span>
          <Icon name="chevron-down" size={13} />
        </>
      }
    >
      {() => <FullTextBlock text={text} label={label} copyLabel={copyLabel} />}
    </LazyDetails>
  );
}

function leadText(model: CompactionCardModel, t: Translate): string {
  if (model.state === "running") {
    return t("chat.compaction.leadRunning");
  }
  if (model.state === "done") {
    return t("chat.compaction.leadDone");
  }
  return t("chat.compaction.leadFailed", {
    reason: compactionReasonLabel(model.fallbackReason, t),
  });
}

function HandoffSection({
  model,
  memoryTitles,
}: {
  readonly model: CompactionCardModel;
  readonly memoryTitles?: ReadonlyMap<number, string>;
}) {
  const { t } = useI18n();
  if (model.state === "failed") {
    return (
      <>
        <p className="context-card__note">{t("chat.compaction.readsNow")}</p>
        {model.fallbackSummary ? (
          <TextDetails
            label={t("chat.compaction.previousSummary")}
            text={model.fallbackSummary}
            copyLabel={t("chat.boundary.copySummary")}
          />
        ) : null}
      </>
    );
  }
  return (
    <div className="context-card__block compaction-card__handoff">
      <div className="compaction-card__handoff-head">
        <p className="context-card__label">{t("chat.compaction.handoff")}</p>
        {model.handoff && model.state === "done" ? (
          <CopyButton
            value={model.handoff}
            iconOnly
            label={t("chat.compaction.copyHandoff")}
            title={t("chat.compaction.copyHandoff")}
          />
        ) : null}
      </div>
      {model.handoff ? (
        <div className="compaction-card__note">
          <MarkdownBody markdown={model.handoff} memoryTitles={memoryTitles} />
        </div>
      ) : (
        <p className="chat-turn__silent is-live">
          <span className="chat-pulse" aria-hidden="true" />
          {t("chat.compaction.handoffWriting")}
        </p>
      )}
    </div>
  );
}

function CardBody({
  model,
  steps,
  memoryTitles,
  bodyId,
}: {
  readonly model: CompactionCardModel;
  readonly steps?: ReactNode;
  readonly memoryTitles?: ReadonlyMap<number, string>;
  readonly bodyId: string;
}) {
  const { t, formatNumber } = useI18n();
  const modelSeesLabel = model.modelSees
    ? t("chat.boundary.modelSees", {
        count: formatNumber(model.modelSees.length),
      })
    : "";
  return (
    <div className="compaction-card__body" id={bodyId} data-page-context="exclude">
      <p className="context-card__lead">{leadText(model, t)}</p>
      <HandoffSection model={model} memoryTitles={memoryTitles} />
      {model.fullHandoff ? (
        <TextDetails
          label={t("chat.compaction.fullHandoff", {
            count: formatNumber(model.fullHandoff.length),
          })}
          text={model.fullHandoff}
          copyLabel={t("chat.compaction.copyHandoff")}
        />
      ) : null}
      {steps ? (
        <div className="compaction-card__steps">
          <p className="context-card__label">{t("chat.compaction.steps")}</p>
          {steps}
        </div>
      ) : null}
      {model.state === "failed" ? (
        <p className="context-card__note">{t("chat.compaction.keptNote")}</p>
      ) : null}
      {model.prompt ? (
        <TextDetails
          label={t("chat.compaction.prompt")}
          text={model.prompt}
          copyLabel={t("chat.compaction.prompt")}
        />
      ) : null}
      {model.modelSees ? (
        <TextDetails
          label={modelSeesLabel}
          text={model.modelSees}
          copyLabel={t("chat.boundary.copyModelSees")}
        />
      ) : null}
    </div>
  );
}

/**
 * The agent's own compaction turn as one collapsed card: the request it
 * received, the steps it took, and the handoff note it left itself.
 */
export function CompactionTurnCard({
  model,
  steps,
  memoryTitles,
}: {
  readonly model: CompactionCardModel;
  /** The steps, rendered by the caller with the usual step components. */
  readonly steps?: ReactNode;
  readonly memoryTitles?: ReadonlyMap<number, string>;
}) {
  const { t } = useI18n();
  const [expanded, setExpanded] = useState(false);
  const bodyId = useId();
  return (
    <article
      className={`context-card context-card--compaction compaction-card is-${model.state}`}
    >
      <span className="visually-hidden" aria-live="polite">
        {t(TITLE_KEYS[model.state])}
      </span>
      <Header
        model={model}
        expanded={expanded}
        bodyId={bodyId}
        onToggle={() => setExpanded((value) => !value)}
      />
      {expanded ? (
        <CardBody
          model={model}
          steps={steps}
          memoryTitles={memoryTitles}
          bodyId={bodyId}
        />
      ) : null}
    </article>
  );
}
