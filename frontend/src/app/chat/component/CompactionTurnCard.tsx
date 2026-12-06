import {
  useEffect,
  useId,
  useLayoutEffect,
  useRef,
  useState,
  type ReactNode,
} from "react";

import { Badge } from "../../component/Badge";
import { CopyButton } from "../../component/CopyButton";
import { Icon } from "../../component/Icon";
import { useI18n, type Translate, type TranslationKey } from "../../i18n";
import { isNearBottom } from "../scroll-follow";
import { splitThinkingDuration } from "../thinking-panel";
import type { CompactionTurnState, TimelineCompaction } from "../timeline";
import { assistantText, isRecord, numberValue, userText } from "../types";
import { parseCompaction } from "./compaction-parts";
import { MarkdownBody } from "./MarkdownBody";
import { FullTextBlock, LazyDetails } from "./ToolFullRecord";

export type CompactionCardState = CompactionTurnState;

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
  /** Live status items (activity, step, retry, note length), while running. */
  readonly liveMeta: readonly string[];
  /** Epoch ms the live turn started, for its elapsed time. */
  readonly startedAt: number | null;
  /** Epoch ms the live turn settled, for how long it took. */
  readonly endedAt: number | null;
  /** The handoff note is streaming right now. */
  readonly writing: boolean;
}

const REASON_KEYS = {
  timeout: "chat.compaction.reasonTimeout",
  provider_error: "chat.compaction.reasonProvider",
  empty: "chat.compaction.reasonEmpty",
  stopped: "chat.compaction.reasonStopped",
  quota: "chat.compaction.reasonQuota",
  too_long: "chat.compaction.reasonTooLong",
  output_limit: "chat.compaction.reasonOutputLimit",
  content_filter: "chat.compaction.reasonContentFilter",
  refusal: "chat.compaction.reasonRefusal",
  not_configured: "chat.compaction.reasonNotConfigured",
  nothing_to_summarize: "chat.compaction.reasonNothing",
} as const;

const TITLE_KEYS: Readonly<Record<CompactionCardState, TranslationKey>> = {
  running: "chat.compaction.running",
  done: "chat.compaction.done",
  failed: "chat.compaction.failed",
  stopped: "chat.compaction.stopped",
  ended: "chat.compaction.ended",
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

/** Nothing changed: the turn ended without a boundary. */
function unchanged(state: CompactionCardState): boolean {
  return state === "stopped" || state === "ended";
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
    fallbackSummary: item.state === "failed" ? summary : null,
    modelSees: raw,
    liveMeta: [],
    startedAt: null,
    endedAt: null,
    writing: false,
  };
}

/** "12s" or "1m 5s", the same wording as a reply's thinking time. */
function formatElapsed(ms: number, t: Translate): string {
  const { minutes, seconds } = splitThinkingDuration(ms);
  return minutes > 0
    ? t("chat.assistant.durationMinutes", { minutes, seconds })
    : t("chat.assistant.durationSeconds", { seconds });
}

/** Re-render once a second while `active`, returning the current epoch ms. */
function useSecondTicker(active: boolean): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!active) {
      return undefined;
    }
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [active]);
  return now;
}

function metaItems(
  model: CompactionCardModel,
  t: Translate,
  formatNumber: (value: number) => string,
  formatDateTime: (value: string) => string,
  now: number,
): string[] {
  if (model.state === "running") {
    const meta = [...model.liveMeta];
    // The elapsed time appears after a short moment, so a quick turn
    // never flickers a "0s".
    if (model.startedAt !== null && now - model.startedAt >= 2000) {
      meta.push(formatElapsed(now - model.startedAt, t));
    }
    return meta;
  }
  const meta: string[] = [];
  if (model.state === "failed") {
    meta.push(t("chat.compaction.failedMeta"));
    if (model.fallbackReason !== null) {
      meta.push(
        t("chat.compaction.failedBecause", {
          reason: compactionReasonLabel(model.fallbackReason, t),
        }),
      );
    }
  } else if (model.state === "stopped") {
    meta.push(t("chat.compaction.stoppedMeta"));
  } else if (model.state === "ended") {
    meta.push(t("chat.compaction.endedMeta"));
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
  // A turn that just ran in this view says how long it took.
  if (model.startedAt !== null && model.endedAt !== null) {
    meta.push(
      t("chat.compaction.took", {
        duration: formatElapsed(model.endedAt - model.startedAt, t),
      }),
    );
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
  const now = useSecondTicker(model.state === "running" && model.startedAt !== null);
  const meta = metaItems(model, t, formatNumber, formatDateTime, now);
  return (
    <button
      type="button"
      className="context-card__head compaction-card__toggle"
      aria-expanded={expanded}
      // The body exists only while expanded.
      aria-controls={expanded ? bodyId : undefined}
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
  switch (model.state) {
    case "running":
      return t("chat.compaction.leadRunning");
    case "done":
      return t("chat.compaction.leadDone");
    case "stopped":
      return t("chat.compaction.leadStopped");
    case "ended":
      return t("chat.compaction.leadEnded");
    default:
      return t("chat.compaction.leadFailed", {
        reason: compactionReasonLabel(model.fallbackReason, t),
      });
  }
}

function HandoffSection({
  model,
  memoryTitles,
}: {
  readonly model: CompactionCardModel;
  readonly memoryTitles?: ReadonlyMap<number, string>;
}) {
  const { t } = useI18n();
  if (unchanged(model.state)) {
    return null;
  }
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
        <NoteBox
          text={model.handoff}
          writing={model.writing}
          label={t("chat.compaction.handoff")}
          memoryTitles={memoryTitles}
        />
      ) : (
        <p className="context-card__note">{t("chat.compaction.handoffPending")}</p>
      )}
    </div>
  );
}

/**
 * The note in its own scroll box, so keyboard readers can reach it. While the
 * note streams, the box follows its end unless the reader scrolled up in it.
 */
function NoteBox({
  text,
  writing,
  label,
  memoryTitles,
}: {
  readonly text: string;
  readonly writing: boolean;
  readonly label: string;
  readonly memoryTitles?: ReadonlyMap<number, string>;
}) {
  const boxRef = useRef<HTMLDivElement | null>(null);
  const followRef = useRef(true);
  useLayoutEffect(() => {
    const box = boxRef.current;
    if (box === null || !writing || !followRef.current) {
      return;
    }
    // An instant jump, never a smooth scroll, so reduced motion is respected.
    box.scrollTop = box.scrollHeight;
  }, [text, writing]);
  return (
    <div
      ref={boxRef}
      className={
        writing ? "compaction-card__note is-writing" : "compaction-card__note"
      }
      role="region"
      tabIndex={0}
      aria-label={label}
      aria-busy={writing}
      onScroll={(event) => {
        followRef.current = isNearBottom(event.currentTarget);
      }}
    >
      <MarkdownBody markdown={text} memoryTitles={memoryTitles} />
    </div>
  );
}

function CardBody({
  model,
  steps,
  thinking,
  memoryTitles,
  bodyId,
}: {
  readonly model: CompactionCardModel;
  readonly steps?: ReactNode;
  readonly thinking?: ReactNode;
  readonly memoryTitles?: ReadonlyMap<number, string>;
  readonly bodyId: string;
}) {
  const { t, formatNumber } = useI18n();
  const modelSeesLabel = model.modelSees
    ? t("chat.boundary.modelSees", {
        count: formatNumber(model.modelSees.length),
      })
    : "";
  const ranSteps = steps !== null && steps !== undefined;
  const stepsBlock = ranSteps ? (
    <div className="compaction-card__steps">
      <p className="context-card__label">{t("chat.compaction.steps")}</p>
      {steps}
    </div>
  ) : null;
  if (model.state === "running") {
    // While it runs, the body reads in the order things happen: the steps
    // taken so far, the current thinking, then the note as it is written.
    return (
      <div
        className="compaction-card__body"
        id={bodyId}
        data-page-context="exclude"
      >
        <p className="context-card__lead">{leadText(model, t)}</p>
        {stepsBlock}
        {thinking ? (
          <div className="compaction-card__thinking">{thinking}</div>
        ) : null}
        <HandoffSection model={model} memoryTitles={memoryTitles} />
      </div>
    );
  }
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
      {stepsBlock}
      {model.state === "failed" || (unchanged(model.state) && ranSteps) ? (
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
 * Intermediate prose the agent wrote between its compaction steps: small and
 * muted, with no author, model, or badges, because it is not an answer.
 */
export function CompactionStepProse({
  text,
  memoryTitles,
  id,
}: {
  readonly text: string;
  readonly memoryTitles?: ReadonlyMap<number, string>;
  readonly id?: string;
}) {
  if (text.trim().length === 0) {
    return null;
  }
  return (
    <div className="compaction-card__prose" id={id}>
      <MarkdownBody markdown={text} memoryTitles={memoryTitles} />
    </div>
  );
}

/**
 * The agent's own compaction turn as one collapsed card: the request it
 * received, the steps it took, and the handoff note it left itself.
 *
 * The expanded state may be held by the caller, keyed by the compaction run,
 * so it survives the switch from the live card to the stored one.
 */
export function CompactionTurnCard({
  model,
  steps,
  thinking,
  memoryTitles,
  expanded: controlledExpanded,
  onExpandedChange,
}: {
  readonly model: CompactionCardModel;
  /** The steps, rendered by the caller with the usual step components. */
  readonly steps?: ReactNode;
  /** The current step's live thinking, shown while the turn runs. */
  readonly thinking?: ReactNode;
  readonly memoryTitles?: ReadonlyMap<number, string>;
  readonly expanded?: boolean;
  readonly onExpandedChange?: (expanded: boolean) => void;
}) {
  const { t } = useI18n();
  const [localExpanded, setLocalExpanded] = useState(false);
  const expanded = controlledExpanded ?? localExpanded;
  // Announce a running turn and each change of state while the card is on
  // screen, never the settled state a stored card already had when it mounted.
  const [mountedState] = useState(model.state);
  const announcement =
    model.state === "running" || model.state !== mountedState
      ? t(TITLE_KEYS[model.state])
      : "";
  const bodyId = useId();
  const toggle = () => {
    const next = !expanded;
    setLocalExpanded(next);
    onExpandedChange?.(next);
  };
  return (
    <div className="compaction-turn">
      <article
        className={`context-card context-card--compaction compaction-card is-${model.state}`}
      >
        <span className="visually-hidden" aria-live="polite" aria-atomic="true">
          {announcement}
        </span>
        <Header
          model={model}
          expanded={expanded}
          bodyId={bodyId}
          onToggle={toggle}
        />
        {expanded ? (
          <CardBody
            model={model}
            steps={steps}
            thinking={thinking}
            memoryTitles={memoryTitles}
            bodyId={bodyId}
          />
        ) : null}
      </article>
    </div>
  );
}
