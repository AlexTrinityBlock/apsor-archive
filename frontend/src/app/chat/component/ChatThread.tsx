import { memo, useMemo } from "react";

import { CopyButton } from "../../component/CopyButton";
import { Icon } from "../../component/Icon";
import type {
  AgentApprovalSchema,
  AgentEntrySchema,
} from "../../generated-apis-types/schemas";
import { useI18n } from "../../i18n";
import {
  assistantText,
  continuedEntryIds,
  readToolResultInfo,
  readToolCalls,
  readUserAttachments,
  userText,
  type CitationToken,
  type ResourceMeta,
  type ToolResultInfo,
} from "../types";
import {
  buildTimeline,
  type CompactionRunStatuses,
  toolResultRows,
  type TimelineAssistantStep,
} from "../timeline";
import { PageContextCard } from "../../agent/component/PageContextCard";
import { isPageContextEntry } from "../../agent/page-context";
import { AssistantEntry } from "./AssistantEntry";
import {
  CompactionStepProse,
  CompactionTurnCard,
  compactionModelFromTimeline,
} from "./CompactionTurnCard";
import { ContextBoundaryCard } from "./ContextBoundaryCard";
import { NoticeEntry } from "./NoticeEntry";
import { WakeupDivider } from "./WakeupDivider";
import { isWakeupEntry } from "../wakeup";
import { ScheduleDivider } from "./ScheduleDivider";
import { readScheduleMark } from "../schedule";
import { ExpiredApprovals } from "./ApprovalCard";
import { programCallId } from "../run-code-step";
import { ToolResultCard } from "./ToolResultCard";
import { UserMarginalia } from "./UserMarginalia";

// A compaction request is the system's message to the agent; it is shown
// inside its compaction card, never as a user bubble.
const HIDDEN_KINDS = new Set(["pi.system", "pi.compaction-request"]);

interface ChatThreadProps {
  readonly entries: readonly AgentEntrySchema[];
  readonly memoryTitles?: ReadonlyMap<number, string>;
  /** Tool calls shown by an approval block or the live turn instead. */
  readonly approvalCallIds?: ReadonlySet<string>;
  /** Approvals a schedule expired, shown after the step that asked for them. */
  readonly expiredApprovals?: readonly AgentApprovalSchema[];
  readonly onForkEntry?: (entryId: number) => void;
  readonly forkingEntryId?: number | null;
  readonly forkDisabled?: boolean;
  readonly selectedTraceId?: string | null;
  readonly onSelectTrace?: (traceId: string) => void;
  readonly onOpenCitation?: (token: CitationToken) => void;
  readonly onOpenResource?: (resource: ResourceMeta) => void;
  readonly highlightedEntryId?: number | null;
  /** Run status by run id, for compaction turns without a boundary. */
  readonly compactionRunStatuses?: CompactionRunStatuses;
  /** Which compaction cards are open, by compaction run id. */
  readonly expandedCompactions?: ReadonlyMap<string, boolean>;
  readonly onCompactionExpandedChange?: (runId: string, expanded: boolean) => void;
}

function ForkEntryAction({
  entryId,
  disabled,
  forking,
  onFork,
}: {
  readonly entryId: number;
  readonly disabled: boolean;
  readonly forking: boolean;
  readonly onFork: (entryId: number) => void;
}) {
  const { t } = useI18n();
  return (
    <button
      type="button"
      className="chat-entry__fork"
      onClick={() => onFork(entryId)}
      disabled={disabled}
      title={
        disabled
          ? t("chat.thread.forkDisabled")
          : t("chat.thread.forkHere")
      }
      aria-label={t("chat.thread.forkAria", { entryId })}
      aria-busy={forking || undefined}
    >
      <Icon name="branch" size={11} />
      {forking ? t("chat.thread.forking") : t("chat.thread.fork")}
    </button>
  );
}

function CopyEntryAction({ value }: { readonly value: string }) {
  const { t } = useI18n();
  if (value.trim().length === 0) {
    return null;
  }
  return (
    <CopyButton
      value={value}
      iconOnly
      label={t("chat.thread.copyMessage")}
      title={t("chat.thread.copyMessageTitle")}
      className="chat-entry__copy"
    />
  );
}

function entryCopyValue(entry: AgentEntrySchema): string {
  if (entry.kind === "pi.user") {
    return userText(entry);
  }
  if (entry.kind === "pi.assistant") {
    return assistantText(entry);
  }
  return "";
}

function ThreadEntry({
  entry,
  toolResults,
  approvalCallIds,
  memoryTitles,
  onForkEntry,
  forkingEntryId,
  forkDisabled,
  selectedTraceId,
  onSelectTrace,
  onOpenCitation,
  onOpenResource,
  continued = false,
}: {
  readonly entry: AgentEntrySchema;
  readonly toolResults: ReadonlyMap<string, ToolResultInfo>;
  readonly approvalCallIds?: ReadonlySet<string>;
  readonly memoryTitles?: ReadonlyMap<number, string>;
  readonly onForkEntry?: (entryId: number) => void;
  readonly forkingEntryId?: number | null;
  readonly forkDisabled?: boolean;
  readonly selectedTraceId?: string | null;
  readonly onSelectTrace?: (traceId: string) => void;
  readonly onOpenCitation?: (token: CitationToken) => void;
  readonly onOpenResource?: (resource: ResourceMeta) => void;
  readonly continued?: boolean;
}) {
  if (isPageContextEntry(entry)) {
    return <PageContextCard entry={entry} />;
  }
  if (isWakeupEntry(entry)) {
    return <WakeupDivider entryId={entry.id} />;
  }
  const scheduleMark = readScheduleMark(entry);
  if (scheduleMark !== null) {
    return (
      <ScheduleDivider
        entryId={entry.id}
        mark={scheduleMark}
        createdAt={entry.created_at}
      />
    );
  }
  const forkAction =
    onForkEntry && (entry.kind === "pi.user" || entry.kind === "pi.assistant") ? (
      <ForkEntryAction
        entryId={entry.id}
        disabled={forkDisabled === true || forkingEntryId === entry.id}
        forking={forkingEntryId === entry.id}
        onFork={onForkEntry}
      />
    ) : null;
  const copyValue = entryCopyValue(entry);
  const headerAction = forkAction ? (
    <span className="chat-entry__actions">{forkAction}</span>
  ) : null;
  const copyAction =
    copyValue.trim().length > 0 ? <CopyEntryAction value={copyValue} /> : null;
  switch (entry.kind) {
    case "pi.user":
      return (
        <UserMarginalia
          text={userText(entry)}
          attachments={readUserAttachments(entry)}
          createdAt={entry.created_at}
          action={headerAction}
          copyAction={copyAction}
        />
      );
    case "pi.assistant":
      return (
        <AssistantEntry
          entry={entry}
          toolResults={toolResults}
          approvalCallIds={approvalCallIds}
          memoryTitles={memoryTitles}
          action={headerAction}
          copyAction={copyAction}
          selectedTraceId={selectedTraceId}
          onSelectTrace={onSelectTrace}
          onOpenCitation={onOpenCitation}
          continued={continued}
        />
      );
    case "pi.tool-result":
      return (
        <ToolResultCard
          entry={entry}
          selectedTraceId={selectedTraceId}
          onSelectTrace={onSelectTrace}
          onOpenResource={onOpenResource}
        />
      );
    case "pi.compaction":
    case "pi.reset":
      return <ContextBoundaryCard entry={entry} />;
    case "ui.notice":
      return <NoticeEntry entry={entry} />;
    default:
      return null;
  }
}

/**
 * A compaction turn's steps, rendered like the live card: tool cards plus
 * small muted prose, with no author, model, badges, or actions.
 */
function CompactionSteps({
  steps,
  memoryTitles,
  highlightedEntryId,
  selectedTraceId,
  onSelectTrace,
  onOpenResource,
}: {
  readonly steps: readonly TimelineAssistantStep[];
  readonly memoryTitles?: ReadonlyMap<number, string>;
  readonly highlightedEntryId: number | null;
  readonly selectedTraceId?: string | null;
  readonly onSelectTrace?: (traceId: string) => void;
  readonly onOpenResource?: (resource: ResourceMeta) => void;
}) {
  return (
    <div className="compaction-card__step-list chat-tool-flow">
      {steps.map((step) => (
        <div
          className={`${entryClassName(step.entry.id === highlightedEntryId)} compaction-card__step`}
          id={`entry-${step.entry.id}`}
          key={`compaction-step-${step.entry.id}`}
        >
          <CompactionStepProse text={step.text} memoryTitles={memoryTitles} />
          {toolResultRows(step.results).map((result) => (
            <div
              className={entryClassName(result.entry.id === highlightedEntryId)}
              id={`entry-${result.entry.id}`}
              key={result.entry.id}
            >
              <ToolResultCard
                entry={result.entry}
                step={step.step}
                nested={result.nested}
                selectedTraceId={selectedTraceId}
                onSelectTrace={onSelectTrace}
                onOpenResource={onOpenResource}
              />
            </div>
          ))}
        </div>
      ))}
    </div>
  );
}

function entryClassName(highlighted: boolean): string {
  return highlighted ? "chat-entry is-highlighted" : "chat-entry";
}

const NO_RUN_STATUSES: CompactionRunStatuses = {};
const NO_EXPANDED: ReadonlyMap<string, boolean> = new Map();
const NO_APPROVALS: readonly AgentApprovalSchema[] = [];

/** Expired approvals by the tool call that asked: a program's `run_code` call, or the call itself. */
function approvalsByCall(
  approvals: readonly AgentApprovalSchema[],
): ReadonlyMap<string, AgentApprovalSchema[]> {
  const map = new Map<string, AgentApprovalSchema[]>();
  for (const approval of approvals) {
    const key = programCallId(approval.tool_call_id) ?? approval.tool_call_id;
    map.set(key, [...(map.get(key) ?? []), approval]);
  }
  return map;
}

/** The reading view for one transcript: turns, tool steps, and context boundaries. */
export const ChatThread = memo(function ChatThread({
  entries,
  memoryTitles,
  approvalCallIds,
  expiredApprovals = NO_APPROVALS,
  onForkEntry,
  forkingEntryId = null,
  forkDisabled = false,
  selectedTraceId = null,
  onSelectTrace,
  onOpenCitation,
  onOpenResource,
  highlightedEntryId = null,
  compactionRunStatuses = NO_RUN_STATUSES,
  expandedCompactions = NO_EXPANDED,
  onCompactionExpandedChange,
}: ChatThreadProps) {
  const toolResults = useMemo(() => {
    const result = new Map<string, ToolResultInfo>();
    for (const entry of entries) {
      if (entry.kind !== "pi.tool-result") {
        continue;
      }
      const info = readToolResultInfo(entry);
      if (info.callId) {
        result.set(info.callId, info);
      }
    }
    return result;
  }, [entries]);

  // Every assistant step and its immediately following tool results stay in
  // transcript order. Nothing linked is folded out of the reading view.
  const timeline = useMemo(
    () => buildTimeline(entries, compactionRunStatuses),
    [compactionRunStatuses, entries],
  );
  // A cut-off answer is continued below when a later entry names it.
  const continuedIds = useMemo(() => continuedEntryIds(entries), [entries]);
  const expiredByCall = useMemo(
    () => approvalsByCall(expiredApprovals),
    [expiredApprovals],
  );

  return (
    <div className="chat-thread">
      <div className="chat-thread__list">
        {timeline.map((item) => {
          if (item.kind === "compaction") {
            const anchor = item.boundary ?? item.requests[0] ?? null;
            return (
              <div
                className={entryClassName(
                  anchor !== null && anchor.id === highlightedEntryId,
                )}
                id={anchor !== null ? `entry-${anchor.id}` : undefined}
                data-compaction-run={item.runId}
                key={`compaction-${item.runId}`}
              >
                <CompactionTurnCard
                  model={compactionModelFromTimeline(item)}
                  memoryTitles={memoryTitles}
                  expanded={expandedCompactions.get(item.runId) ?? false}
                  onExpandedChange={
                    onCompactionExpandedChange
                      ? (next) => onCompactionExpandedChange(item.runId, next)
                      : undefined
                  }
                  steps={
                    item.steps.length > 0 ? (
                      <CompactionSteps
                        steps={item.steps}
                        memoryTitles={memoryTitles}
                        highlightedEntryId={highlightedEntryId}
                        selectedTraceId={selectedTraceId}
                        onSelectTrace={onSelectTrace}
                        onOpenResource={onOpenResource}
                      />
                    ) : null
                  }
                />
              </div>
            );
          }
          if (item.kind === "entry") {
            if (HIDDEN_KINDS.has(item.entry.kind)) {
              return null;
            }
            return (
              <div
                className={entryClassName(item.entry.id === highlightedEntryId)}
                id={`entry-${item.entry.id}`}
                key={item.entry.id}
              >
                <ThreadEntry
                  entry={item.entry}
                  toolResults={toolResults}
                  approvalCallIds={approvalCallIds}
                  memoryTitles={memoryTitles}
                  onForkEntry={onForkEntry}
                  forkingEntryId={forkingEntryId}
                  forkDisabled={forkDisabled}
                  selectedTraceId={selectedTraceId}
                  onSelectTrace={onSelectTrace}
                  onOpenCitation={onOpenCitation}
                  onOpenResource={onOpenResource}
                  continued={continuedIds.has(item.entry.id)}
                />
              </div>
            );
          }

          const forkAction =
            onForkEntry !== undefined ? (
              <ForkEntryAction
                entryId={item.entry.id}
                disabled={
                  forkDisabled === true || forkingEntryId === item.entry.id
                }
                forking={forkingEntryId === item.entry.id}
                onFork={onForkEntry}
              />
            ) : null;
          const copyValue = item.text;
          const headerAction = forkAction ? (
            <span className="chat-entry__actions">{forkAction}</span>
          ) : null;
          const copyAction =
            copyValue.trim().length > 0 ? (
              <CopyEntryAction value={copyValue} />
            ) : null;

          return (
            <div className="chat-timeline__turn" key={`assistant-${item.entry.id}`}>
              <div
                className={entryClassName(item.entry.id === highlightedEntryId)}
                id={`entry-${item.entry.id}`}
              >
                <AssistantEntry
                  entry={item.entry}
                  toolResults={toolResults}
                  approvalCallIds={approvalCallIds}
                  memoryTitles={memoryTitles}
                  action={headerAction}
                  copyAction={copyAction}
                  hasToolStep={item.results.length > 0}
                  selectedTraceId={selectedTraceId}
                  onSelectTrace={onSelectTrace}
                  onOpenCitation={onOpenCitation}
                  continued={continuedIds.has(item.entry.id)}
                />
              </div>
              {toolResultRows(item.results).map((result) => (
                <div
                  className={entryClassName(
                    result.entry.id === highlightedEntryId,
                  )}
                  id={`entry-${result.entry.id}`}
                  key={result.entry.id}
                >
                  <ToolResultCard
                    entry={result.entry}
                    step={item.step}
                    nested={result.nested}
                    selectedTraceId={selectedTraceId}
                    onSelectTrace={onSelectTrace}
                    onOpenResource={onOpenResource}
                  />
                </div>
              ))}
              <ExpiredApprovals
                approvals={readToolCalls(item.entry).flatMap(
                  (call) => expiredByCall.get(call.id) ?? [],
                )}
              />
            </div>
          );
        })}
      </div>
    </div>
  );
});
