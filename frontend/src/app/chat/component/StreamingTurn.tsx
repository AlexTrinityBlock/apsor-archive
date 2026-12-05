import { memo, useEffect, useState } from "react";

import { Badge } from "../../component/Badge";
import { Icon } from "../../component/Icon";
import { useI18n, type Translate } from "../../i18n";
import type {
  ChatStreamTool,
  ChatStreamView,
} from "../hook/useChatStream";
import type {
  ChatStreamCompaction,
  ChatStreamSegment,
} from "../hook/stream-reducer";
import type {
  CitationToken,
  ResourceMeta,
  ToolResultMeta,
} from "../types";
import { useLiveSpeaker } from "../hook/useLiveSpeaker";
import { MarkdownBody } from "./MarkdownBody";
import { ReplyAuthor } from "./ReplyAuthor";
import { ThinkingBlock } from "./ThinkingBlock";
import {
  CompactionTurnCard,
  compactionActionKey,
  type CompactionCardModel,
} from "./CompactionTurnCard";
import { thinkingPinKey } from "../thinking-panel";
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

interface StreamingToolStepProps {
  readonly tool: ChatStreamTool;
  readonly step: number;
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
  step,
  selected,
  onSelect,
  onOpenResource,
}: StreamingToolStepProps) {
  return (
    <ToolStepCard
      meta={asResult(tool)}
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

/** The card model of a compaction turn as it streams. */
function liveCompactionModel(
  compaction: ChatStreamCompaction,
  segments: readonly ChatStreamSegment[],
  t: Translate,
): CompactionCardModel {
  const last = segments.at(-1);
  const runningTool =
    last?.toolCalls.find((tool) => tool.status === "running") ?? null;
  const note =
    last !== undefined && last.toolCalls.length === 0 && last.text.trim()
      ? last.text
      : null;
  const liveLine =
    compaction.status === "running"
      ? t("chat.compaction.liveStep", {
          n: Math.max(1, segments.length),
          action: t(compactionActionKey(runningTool?.name ?? null)),
        })
      : null;
  return {
    state: compaction.status,
    auto: compaction.auto,
    fallbackReason: compaction.fallbackReason,
    steps: segments.length > 0 ? segments.length : null,
    memories: null,
    notes: null,
    folded: null,
    createdAt: null,
    handoff: compaction.status === "failed" ? null : note,
    fullHandoff: null,
    prompt: null,
    fallbackSummary: null,
    modelSees: null,
    liveLine,
  };
}

/** The optimistic turn shown while the SSE stream is open. */
export const StreamingTurn = memo(function StreamingTurn({
  stream,
  memoryTitles,
  selectedTraceId = null,
  onSelectTrace,
  onOpenCitation,
  onOpenResource,
}: StreamingTurnProps) {
  const { t, formatNumber } = useI18n();
  const total = stream.usage.total_tokens;
  const visibleSegments = stream.segments.filter(
    (segment) =>
      segment.text.trim().length > 0 ||
      segment.toolCalls.length > 0 ||
      segment.reasoning.trim().length > 0,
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
                const own = visibleSegments.filter(
                  (item) => item.compactionRunId === runId,
                );
                const tools = own.flatMap((item) =>
                  item.toolCalls.map((tool) => ({ tool, step: item.index })),
                );
                return (
                  <CompactionTurnCard
                    key={`compaction-${runId}`}
                    model={liveCompactionModel(compaction, own, t)}
                    memoryTitles={memoryTitles}
                    steps={
                      tools.length > 0 ? (
                        <div className="chat-tool-flow">
                          {tools.map(({ tool, step }) => (
                            <StreamingToolStep
                              key={tool.id}
                              tool={tool}
                              step={step}
                              selected={selectedTraceId === tool.id}
                              onSelect={onSelectTrace}
                              onOpenResource={onOpenResource}
                            />
                          ))}
                        </div>
                      ) : null
                    }
                  />
                );
              }
              const writing =
                running &&
                segment.index === lastIndex &&
                segment.toolCalls.length === 0;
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
                {segment.toolCalls.length > 0 ? (
                  <div className="chat-tool-flow">
                    {segment.toolCalls.map((tool) => (
                      <StreamingToolStep
                        key={tool.id}
                        tool={tool}
                        step={segment.index}
                        selected={selectedTraceId === tool.id}
                        onSelect={onSelectTrace}
                        onOpenResource={onOpenResource}
                      />
                    ))}
                  </div>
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
                <CompactionTurnCard
                  key={`compaction-${compaction.runId}`}
                  model={liveCompactionModel(compaction, [], t)}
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

        {stream.error ? (
          <div className="chat-turn__error" role="status">
            <Icon name="info" size={15} />
            <div>
              <strong>{stream.error.code}</strong>
              <p>{stream.error.detail}</p>
            </div>
          </div>
        ) : null}

        {total !== undefined && total > 0 ? (
          <p className="chat-turn__usage-note">
            {t("chat.streaming.tokens", { count: formatNumber(total) })}
          </p>
        ) : null}
      </article>
    </div>
  );
});
