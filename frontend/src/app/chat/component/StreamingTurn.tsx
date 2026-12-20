import { memo, useEffect, useMemo, useState } from "react";

import { Badge } from "../../component/Badge";
import { Icon } from "../../component/Icon";
import { useI18n, type Translate, type TranslationKey } from "../../i18n";
import type { AgentStepRetryKind } from "../../../apis/agent-stream";
import type {
  ChatStreamTool,
  ChatStreamView,
} from "../hook/useChatStream";
import type {
  ChatStreamCompaction,
  ChatStreamFailure,
  ChatStreamSegment,
} from "../hook/stream-reducer";
import type {
  CitationToken,
  ResourceMeta,
  ToolResultMeta,
} from "../types";
import { useLiveSpeaker } from "../hook/useLiveSpeaker";
import { MarkdownBody } from "./MarkdownBody";
import { FailureCard, ProviderErrorBlock } from "./ProviderErrorBlock";
import { readProviderErrorDetails } from "../provider-error";
import { ReplyAuthor } from "./ReplyAuthor";
import { ThinkingBlock } from "./ThinkingBlock";
import {
  CompactionStepProse,
  CompactionTurnCard,
  type CompactionCardModel,
} from "./CompactionTurnCard";
import {
  compactionActivity,
  compactionActivityKey,
  compactionRetry,
  compactionStepPosition,
  liveNoteText,
  splitCompactionSegments,
} from "../compaction-live";
import { AWAITING_APPROVAL, isProgramLookup } from "../run-code-step";
import { thinkingPinKey } from "../thinking-panel";
import { ToolDraftStep } from "./ToolDraftStep";
import { ToolStepCard } from "./ToolStepCard";
import { UserMarginalia } from "./UserMarginalia";
import { finishReasonLabel, finishReasonTone } from "./status";

interface StreamingTurnProps {
  readonly stream: ChatStreamView;
  readonly memoryTitles?: ReadonlyMap<number, string>;
  readonly selectedTraceId?: string | null;
  readonly onSelectTrace?: (traceId: string) => void;
  readonly onOpenCitation?: (token: CitationToken) => void;
  readonly onOpenResource?: (resource: ResourceMeta) => void;
  /** Which compaction cards are open, by compaction run id. */
  readonly expandedCompactions?: ReadonlyMap<string, boolean>;
  readonly onCompactionExpandedChange?: (runId: string, expanded: boolean) => void;
}

function pageContextLabel(stream: ChatStreamView, t: Translate): string {
  if (!stream.pageContextAttached) {
    return t("chat.streaming.pageAttached");
  }
  if (stream.pageContextEntryId === null) {
    return t("chat.streaming.pageCaptured");
  }
  return t("chat.streaming.pageCapturedEntry", {
    id: stream.pageContextEntryId,
  });
}

function asResult(tool: ChatStreamTool): ToolResultMeta {
  return {
    tool: tool.name,
    status: tool.status,
    errorCode: tool.errorCode,
    durationMs: tool.durationMs,
    arguments: tool.arguments,
    resource: tool.resource,
    data: tool.data,
    detail: null,
  };
}

/**
 * A step's tools as rows: each run_code card, then the real tool calls its
 * program made at the same level and in run order. A program's tool lookups
 * stay on the card's summary and never become rows.
 */
function toolRows(tools: readonly ChatStreamTool[]): readonly ChatStreamTool[] {
  if (!tools.some((tool) => tool.parentId)) {
    return tools;
  }
  const ids = new Set(tools.map((tool) => tool.id));
  const rows: ChatStreamTool[] = [];
  for (const tool of tools) {
    if (tool.parentId && ids.has(tool.parentId)) {
      continue;
    }
    if (tool.parentId && isProgramLookup(tool.name)) {
      continue;
    }
    rows.push(tool);
    if (tool.name === "run_code") {
      rows.push(
        ...tools.filter(
          (child) =>
            child.parentId === tool.id &&
            !isProgramLookup(child.name) &&
            // Its approval card is the row for a call that waits on approval.
            child.status !== AWAITING_APPROVAL,
        ),
      );
    }
  }
  return rows;
}

interface StreamingToolStepProps {
  readonly tool: ChatStreamTool;
  /** The step's tools, where a run_code card finds its program's steps. */
  readonly siblings?: readonly ChatStreamTool[];
  readonly step: number | null;
  readonly selected: boolean;
  readonly onSelect?: (callId: string) => void;
  readonly onOpenResource?: (resource: ResourceMeta) => void;
}

/**
 * One live tool step whose render is owned by the tool's own events.
 *
 * The reducer replaces only the tool object that changed, so a token delta
 * leaves this card's props untouched. Memoizing the card keeps a presented PDF
 * or chart mounted and untouched while the assistant prose streams above it.
 */
const StreamingToolStep = memo(function StreamingToolStep({
  tool,
  siblings,
  step,
  selected,
  onSelect,
  onOpenResource,
}: StreamingToolStepProps) {
  const programSteps = useMemo(
    () =>
      tool.name === "run_code" && siblings
        ? siblings.filter((child) => child.parentId === tool.id).map(asResult)
        : undefined,
    [siblings, tool.id, tool.name],
  );
  return (
    <ToolStepCard
      meta={asResult(tool)}
      programSteps={programSteps}
      step={step}
      entryId={tool.entryId}
      callId={tool.id}
      selected={selected}
      onSelect={onSelect}
      onOpenResource={onOpenResource}
    />
  );
});

/**
 * A pulsing wait line with a quiet elapsed counter. It mounts when the wait
 * begins, so the counter measures this wait, not the whole turn; it re-renders
 * only itself once a second.
 */
function WaitingLine({
  label,
  role,
}: {
  readonly label: string;
  readonly role?: "status";
}) {
  const { t } = useI18n();
  const [startedAt] = useState(() => Date.now());
  const [now, setNow] = useState(startedAt);
  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, []);
  const seconds = Math.floor((now - startedAt) / 1000);
  return (
    <p className="chat-turn__silent is-live" role={role}>
      <span className="chat-pulse" aria-hidden="true" />
      {label}
      {seconds >= 2 ? (
        <span className="chat-turn__elapsed" aria-hidden="true">
          {t("chat.assistant.durationSeconds", { seconds })}
        </span>
      ) : null}
    </p>
  );
}

/** The live status items of a running compaction turn, in reading order. */
function liveCompactionMeta(
  compaction: ChatStreamCompaction,
  segments: readonly ChatStreamSegment[],
  note: string | null,
  t: Translate,
  formatNumber: (value: number) => string,
): string[] {
  const meta = [t(compactionActivityKey(compactionActivity(compaction, segments)))];
  const position = compactionStepPosition(compaction, segments);
  if (position !== null) {
    meta.push(
      position.max === null
        ? t("chat.compaction.stepNumber", { n: position.step })
        : t("chat.compaction.stepOf", { n: position.step, max: position.max }),
    );
  }
  const retry = compactionRetry(compaction);
  if (retry !== null) {
    meta.push(
      t("chat.compaction.attemptOf", { n: retry.attempt, max: retry.max }),
    );
  }
  if (note !== null) {
    meta.push(
      t("chat.compaction.noteChars", { count: formatNumber(note.length) }),
    );
  }
  return meta;
}

/** The card model of a compaction turn as it streams. */
function liveCompactionModel(
  compaction: ChatStreamCompaction,
  segments: readonly ChatStreamSegment[],
  t: Translate,
  formatNumber: (value: number) => string,
): CompactionCardModel {
  const running = compaction.status === "running";
  const note = liveNoteText(splitCompactionSegments(segments));
  return {
    state: compaction.status,
    auto: compaction.auto,
    fallbackReason: compaction.fallbackReason,
    steps: segments.length > 0 ? segments.length : null,
    memories: null,
    notes: null,
    folded: null,
    createdAt: null,
    handoff: running || compaction.status === "done" ? note : null,
    fullHandoff: null,
    prompt: null,
    fallbackSummary: null,
    modelSees: null,
    liveMeta: running
      ? liveCompactionMeta(compaction, segments, note, t, formatNumber)
      : [],
    startedAt: compaction.startedAt ?? null,
    endedAt: compaction.endedAt ?? null,
    writing:
      running &&
      note !== null &&
      compactionActivity(compaction, segments).kind === "writing",
  };
}

/** The expansion key of a live compaction card; matches the stored card. */
function compactionKey(compaction: ChatStreamCompaction | null): string {
  return compaction?.runId ?? "live-compaction";
}

const PENDING_COMPACTION: ChatStreamCompaction = {
  runId: null,
  auto: false,
  status: "running",
  fallbackReason: null,
  entryId: null,
  startedAt: null,
  endedAt: null,
  progress: null,
};

/** One step's live thinking, in the same panel a reply's thinking uses. */
function LiveStepThinking({
  segment,
  running,
}: {
  readonly segment: ChatStreamSegment;
  readonly running: boolean;
}) {
  if (segment.reasoning.trim().length === 0) {
    return null;
  }
  // No pin key: the stored compaction card shows no thinking to carry a
  // reader's toggle over to.
  return (
    <ThinkingBlock
      text={segment.reasoning}
      tokens={segment.reasoningTokens}
      thinking={running && segment.reasoningSince !== null}
      durationMs={segment.reasoningMs}
      thinkingSince={segment.reasoningSince}
    />
  );
}

interface LiveCompactionCardProps {
  readonly compaction: ChatStreamCompaction;
  readonly segments: readonly ChatStreamSegment[];
  readonly memoryTitles?: ReadonlyMap<number, string>;
  readonly selectedTraceId: string | null;
  readonly onSelectTrace?: (traceId: string) => void;
  readonly onOpenResource?: (resource: ResourceMeta) => void;
  readonly expandedCompactions?: ReadonlyMap<string, boolean>;
  readonly onCompactionExpandedChange?: (runId: string, expanded: boolean) => void;
}

/**
 * One live compaction turn: tool cards and any small muted prose between
 * them, the same way the stored card shows its steps, then the current
 * step's thinking and the handoff note as it streams.
 *
 * It is open while it runs, so the note is seen being written, and closes
 * into the ordinary compaction card when it settles; a reader's own toggle
 * (kept by compaction run) always wins.
 */
function LiveCompactionCard({
  compaction,
  segments,
  memoryTitles,
  selectedTraceId,
  onSelectTrace,
  onOpenResource,
  expandedCompactions,
  onCompactionExpandedChange,
}: LiveCompactionCardProps) {
  const { t, formatNumber } = useI18n();
  const key = compactionKey(compaction);
  const running = compaction.status === "running";
  const { steps, current } = splitCompactionSegments(segments);
  return (
    <CompactionTurnCard
      model={liveCompactionModel(compaction, segments, t, formatNumber)}
      memoryTitles={memoryTitles}
      expanded={expandedCompactions?.get(key) ?? running}
      onExpandedChange={
        onCompactionExpandedChange
          ? (next) => onCompactionExpandedChange(key, next)
          : undefined
      }
      thinking={
        current !== null ? (
          <LiveStepThinking segment={current} running={running} />
        ) : null
      }
      steps={
        steps.length > 0 ? (
          <div className="compaction-card__step-list chat-tool-flow">
            {steps.map((segment) => (
              <div className="compaction-card__step" key={segment.index}>
                <LiveStepThinking segment={segment} running={running} />
                <CompactionStepProse
                  text={segment.text}
                  memoryTitles={memoryTitles}
                />
                {toolRows(segment.toolCalls).map((tool) => (
                  <StreamingToolStep
                    key={tool.id}
                    tool={tool}
                    siblings={tool.name === "run_code" ? segment.toolCalls : undefined}
                    step={segment.index}
                    selected={selectedTraceId === tool.id}
                    onSelect={onSelectTrace}
                    onOpenResource={onOpenResource}
                  />
                ))}
              </div>
            ))}
          </div>
        ) : null
      }
    />
  );
}

function StreamError({ stream }: { readonly stream: ChatStreamView }) {
  if (!stream.error) {
    return null;
  }
  return (
    <FailureCard
      code={stream.error.code}
      detail={stream.error.detail}
      provider={readProviderErrorDetails(stream.error.provider)}
    />
  );
}

/** A stored failed attempt of a live step that the run recovered from. */
function StreamFailure({ failure }: { readonly failure: ChatStreamFailure }) {
  return (
    <FailureCard
      code={failure.code}
      detail={failure.detail}
      provider={readProviderErrorDetails(failure.provider)}
      recovery={failure.recovery}
    />
  );
}

const RETRY_LABEL_KEYS: Readonly<Record<AgentStepRetryKind, TranslationKey>> = {
  reconnect: "chat.streaming.retrying",
  compaction: "chat.streaming.retryingCompaction",
  tool_retry: "chat.streaming.retryingToolCall",
  continue: "chat.streaming.retryingContinue",
};

/**
 * The server is recovering from a failed attempt of this step. A discarded
 * attempt's partial output was already cleared; the details show the
 * provider's error. Only the wait line is announced.
 */
function StreamRetry({ stream }: { readonly stream: ChatStreamView }) {
  const { t } = useI18n();
  const retrying = stream.retrying;
  if (!retrying || stream.status !== "running") {
    return null;
  }
  const label = t(RETRY_LABEL_KEYS[retrying.kind], {
    retry: retrying.retry,
    max: retrying.maxRetries,
  });
  return (
    <div className="chat-turn__retrying">
      <WaitingLine
        key={`retry-${retrying.kind}-${retrying.retry}`}
        label={label}
        role="status"
      />
      <ProviderErrorBlock details={readProviderErrorDetails(retrying.provider)} />
    </div>
  );
}

/**
 * A manual compaction: only the compaction card, never an answer header. A
 * placeholder card runs until the server says the turn has started.
 */
function CompactionOnlyTurn({
  stream,
  memoryTitles,
  selectedTraceId,
  onSelectTrace,
  onOpenResource,
  expandedCompactions,
  onCompactionExpandedChange,
}: StreamingTurnProps & { readonly selectedTraceId: string | null }) {
  const compactions = stream.compactions ?? [];
  const shown =
    compactions.length > 0 || stream.error ? compactions : [PENDING_COMPACTION];
  return (
    <div className="chat-live-turn" aria-busy={stream.status === "running"}>
      {shown.map((compaction) => (
        <LiveCompactionCard
          key={`compaction-${compactionKey(compaction)}`}
          compaction={compaction}
          segments={stream.segments.filter(
            (segment) =>
              compaction.runId !== null &&
              segment.compactionRunId === compaction.runId,
          )}
          memoryTitles={memoryTitles}
          selectedTraceId={selectedTraceId}
          onSelectTrace={onSelectTrace}
          onOpenResource={onOpenResource}
          expandedCompactions={expandedCompactions}
          onCompactionExpandedChange={onCompactionExpandedChange}
        />
      ))}
      <StreamError stream={stream} />
    </div>
  );
}

/** The optimistic turn shown while the SSE stream is open. */
export const StreamingTurn = memo(function StreamingTurn(
  props: StreamingTurnProps,
) {
  if (props.stream.purpose === "compaction") {
    return (
      <CompactionOnlyTurn {...props} selectedTraceId={props.selectedTraceId ?? null} />
    );
  }
  return <AnswerTurn {...props} />;
});

function AnswerTurn({
  stream,
  memoryTitles,
  selectedTraceId = null,
  onSelectTrace,
  onOpenCitation,
  onOpenResource,
  expandedCompactions,
  onCompactionExpandedChange,
}: StreamingTurnProps) {
  const { t, formatNumber } = useI18n();
  const total = stream.usage.total_tokens;
  const visibleSegments = stream.segments.filter(
    (segment) =>
      segment.text.trim().length > 0 ||
      segment.toolCalls.length > 0 ||
      (segment.toolDrafts?.length ?? 0) > 0 ||
      segment.reasoning.trim().length > 0 ||
      (segment.failure ?? null) !== null,
  );
  const compactions = stream.compactions ?? [];
  const answerSegments = visibleSegments.filter(
    (segment) => !segment.compactionRunId,
  );
  const hasHistory = visibleSegments.length > 0 || compactions.length > 0;
  const running = stream.status === "running";
  const compacting = compactions.some((item) => item.status === "running");
  const speaker = useLiveSpeaker();
  const lastIndex = answerSegments.at(-1)?.index ?? null;
  const latest = stream.segments.at(-1);
  // Between steps the turn would otherwise sit silent: the tools have settled
  // (or a new step has begun) and nothing has streamed yet. Say so.
  const awaitingNextStep =
    running &&
    !compacting &&
    hasHistory &&
    latest !== undefined &&
    // The newest step is still blank, so it is filtered out of the view…
    (latest.index !== lastIndex ||
      // …or the newest visible step ended in tool calls that have all settled.
      (latest.toolCalls.length > 0 &&
        (latest.toolDrafts?.length ?? 0) === 0 &&
        latest.toolCalls.every((tool) => tool.status !== "running")));

  return (
    <div className="chat-live-turn" aria-busy={stream.status === "running"}>
      {stream.userContent.length > 0 || stream.userAttachments.length > 0 ? (
        <UserMarginalia
          text={stream.userContent}
          attachments={stream.userAttachments}
          pending
        />
      ) : null}

      <article className="chat-turn chat-turn--agent is-live">
        <header className="chat-turn__author">
          <ReplyAuthor speaker={speaker} live={running} />
          <span className="chat-turn__meta">
            {stream.runId === null
              ? t("chat.streaming.openingRun")
              : t("chat.streaming.run", { id: stream.runId })}
          </span>
          {stream.finishReason ? (
            <Badge
              tone={finishReasonTone(stream.finishReason)}
              title={stream.finishReason}
            >
              {finishReasonLabel(stream.finishReason, t)}
            </Badge>
          ) : null}
        </header>

        {hasHistory ? (
          <div className="chat-timeline chat-timeline--live">
            {visibleSegments.map((segment, position) => {
              const runId = segment.compactionRunId ?? null;
              if (runId !== null) {
                const first = visibleSegments.findIndex(
                  (item) => item.compactionRunId === runId,
                );
                if (first !== position) {
                  return null;
                }
                const compaction = compactions.find(
                  (item) => item.runId === runId,
                );
                if (compaction === undefined) {
                  return null;
                }
                return (
                  <LiveCompactionCard
                    key={`compaction-${runId}`}
                    compaction={compaction}
                    segments={visibleSegments.filter(
                      (item) => item.compactionRunId === runId,
                    )}
                    memoryTitles={memoryTitles}
                    selectedTraceId={selectedTraceId}
                    onSelectTrace={onSelectTrace}
                    onOpenResource={onOpenResource}
                    expandedCompactions={expandedCompactions}
                    onCompactionExpandedChange={onCompactionExpandedChange}
                  />
                );
              }
              const drafts = segment.toolDrafts ?? [];
              const writing =
                running &&
                segment.index === lastIndex &&
                segment.toolCalls.length === 0 &&
                drafts.length === 0;
              const thinking = running && segment.reasoningSince !== null;
              return (
              <div className="chat-timeline__segment" key={segment.index}>
                {segment.reasoning.trim().length > 0 ||
                segment.text.trim().length > 0 ? (
                  <div className="chat-timeline__prose">
                    <p className="chat-timeline__step">
                      {t("chat.timeline.step", { step: segment.index })}
                    </p>
                    <ThinkingBlock
                      text={segment.reasoning}
                      tokens={segment.reasoningTokens}
                      thinking={thinking}
                      durationMs={segment.reasoningMs}
                      thinkingSince={segment.reasoningSince}
                      pinKey={thinkingPinKey(stream.runId, segment.reasoning)}
                    />
                    {segment.text.trim().length > 0 ? (
                      <div
                        className={
                          writing
                            ? "chat-turn__bubble is-writing"
                            : "chat-turn__bubble"
                        }
                      >
                        <MarkdownBody
                          markdown={segment.text}
                          memoryTitles={memoryTitles}
                          onOpenCitation={onOpenCitation}
                        />
                      </div>
                    ) : null}
                  </div>
                ) : null}
                {segment.toolCalls.length > 0 || drafts.length > 0 ? (
                  <div className="chat-tool-flow">
                    {toolRows(segment.toolCalls).map((tool) => (
                      <StreamingToolStep
                        key={tool.id}
                        tool={tool}
                        siblings={tool.name === "run_code" ? segment.toolCalls : undefined}
                        step={segment.index}
                        selected={selectedTraceId === tool.id}
                        onSelect={onSelectTrace}
                        onOpenResource={onOpenResource}
                      />
                    ))}
                    {/* Calls still being written follow the started ones. */}
                    {drafts.map((draft) => (
                      <ToolDraftStep key={`draft-${draft.callIndex}`} draft={draft} />
                    ))}
                  </div>
                ) : null}
                {segment.failure ? (
                  <StreamFailure failure={segment.failure} />
                ) : null}
              </div>
              );
            })}
            {compactions
              .filter(
                (compaction) =>
                  !visibleSegments.some(
                    (segment) => segment.compactionRunId === compaction.runId,
                  ),
              )
              .map((compaction) => (
                <LiveCompactionCard
                  key={`compaction-${compactionKey(compaction)}`}
                  compaction={compaction}
                  segments={[]}
                  memoryTitles={memoryTitles}
                  selectedTraceId={selectedTraceId}
                  onSelectTrace={onSelectTrace}
                  onOpenResource={onOpenResource}
                  expandedCompactions={expandedCompactions}
                  onCompactionExpandedChange={onCompactionExpandedChange}
                />
              ))}
          </div>
        ) : null}

        {awaitingNextStep ? (
          <WaitingLine
            key={`next-${lastIndex ?? 0}`}
            label={t("chat.streaming.nextStep")}
          />
        ) : null}

        {stream.status === "waiting" ? (
          <WaitingLine label={t("chat.streaming.waitingApproval")} role="status" />
        ) : null}

        {!hasHistory && stream.status !== "waiting" && !stream.error ? (
          <WaitingLine label={t("chat.streaming.waitingFirstLine")} />
        ) : null}

        {stream.pageContextKey !== null && stream.runId !== null ? (
          <p className="chat-context-live">
            <Icon name="layers" size={12} />
            {pageContextLabel(stream, t)}
          </p>
        ) : null}

        <StreamRetry stream={stream} />

        <StreamError stream={stream} />

        {total !== undefined && total > 0 ? (
          <p className="chat-turn__usage-note">
            {t("chat.streaming.tokens", { count: formatNumber(total) })}
          </p>
        ) : null}
      </article>
    </div>
  );
}
