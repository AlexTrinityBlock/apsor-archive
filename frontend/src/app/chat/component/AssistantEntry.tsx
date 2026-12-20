import type { ReactNode } from "react";

import { Badge } from "../../component/Badge";
import { Icon } from "../../component/Icon";
import type { AgentEntrySchema } from "../../generated-apis-types/schemas";
import { useI18n, type TranslationKey } from "../../i18n";
import {
  assistantText,
  readAssistantMeta,
  readToolCalls,
  readToolResultParentId,
  type CitationToken,
  type ToolCallMeta,
  type ToolResultInfo,
  type ToolResultMeta,
} from "../types";
import { AWAITING_APPROVAL, programCallId } from "../run-code-step";
import { RunCodeStepCard } from "./RunCodeStepCard";
import { MarkdownBody } from "./MarkdownBody";
import { FailureCard } from "./ProviderErrorBlock";
import { ReplyAuthor } from "./ReplyAuthor";
import { ThinkingBlock } from "./ThinkingBlock";
import { thinkingPinKey } from "../thinking-panel";
import { ToolCallCard } from "./ToolCallCard";
import { ToolStatusBlock } from "./ToolStatusBlock";
import { finishReasonLabel, finishReasonTone } from "./status";

interface AssistantEntryProps {
  readonly entry: AgentEntrySchema;
  readonly toolResults: ReadonlyMap<string, ToolResultInfo>;
  readonly memoryTitles?: ReadonlyMap<number, string>;
  readonly action?: ReactNode;
  readonly copyAction?: ReactNode;
  /** A linked result entry is rendered right after this step. */
  readonly hasToolStep?: boolean;
  /** Calls represented by an approval block or the live turn instead. */
  readonly approvalCallIds?: ReadonlySet<string>;
  readonly selectedTraceId?: string | null;
  readonly onSelectTrace?: (traceId: string) => void;
  readonly onOpenCitation?: (token: CitationToken) => void;
  /** A later assistant entry names this cut-off answer as the one it continues. */
  readonly continued?: boolean;
}

type UsageKey =
  | "prompt"
  | "completion"
  | "total"
  | "reasoning"
  | "cacheHit"
  | "cacheMiss";

/**
 * The steps of a `run_code` program paused on an approval: the steps it
 * recorded, then each call still waiting for the person. Null when nothing
 * of the program waits, so a call that just never finished keeps its chip.
 */
function pausedProgramSteps(
  call: ToolCallMeta,
  toolResults: ReadonlyMap<string, ToolResultInfo>,
  approvalCallIds: ReadonlySet<string> | undefined,
): ToolResultMeta[] | null {
  if (call.name !== "run_code" || !approvalCallIds) {
    return null;
  }
  const waiting = [...approvalCallIds].filter(
    (id) => programCallId(id) === call.id,
  );
  if (waiting.length === 0) {
    return null;
  }
  const recorded = [...toolResults.values()]
    .filter((info) => readToolResultParentId(info.entry) === call.id)
    .map((info) => info.meta);
  return [
    ...recorded,
    ...waiting.map(
      (): ToolResultMeta => ({
        tool: null,
        status: AWAITING_APPROVAL,
        errorCode: null,
        durationMs: null,
        arguments: null,
        resource: null,
        data: null,
        detail: null,
      }),
    ),
  ];
}

function usageRows(
  usage: Readonly<Record<string, number>>,
): ReadonlyArray<{ key: UsageKey; value: number }> {
  const rows: Array<{ key: UsageKey; value: number }> = [
    { key: "prompt", value: usage.prompt_tokens ?? 0 },
    { key: "completion", value: usage.completion_tokens ?? 0 },
    { key: "total", value: usage.total_tokens ?? 0 },
    { key: "reasoning", value: usage.reasoning_tokens ?? 0 },
    { key: "cacheHit", value: usage.prompt_cache_hit_tokens ?? 0 },
    { key: "cacheMiss", value: usage.prompt_cache_miss_tokens ?? 0 },
  ];
  return rows.filter((row) => row.value > 0);
}

const USAGE_LABEL_KEYS: Readonly<Record<UsageKey, TranslationKey>> = {
  prompt: "chat.assistant.usagePrompt",
  completion: "chat.assistant.usageCompletion",
  total: "chat.assistant.usageTotal",
  reasoning: "chat.assistant.usageReasoning",
  cacheHit: "chat.assistant.usageCacheHit",
  cacheMiss: "chat.assistant.usageCacheMiss",
};

/** An archival assistant step: pending tool chips, prose, citations, and usage. */
export function AssistantEntry({
  entry,
  toolResults,
  memoryTitles,
  action,
  copyAction,
  hasToolStep = false,
  approvalCallIds,
  selectedTraceId = null,
  onSelectTrace,
  onOpenCitation,
  continued = false,
}: AssistantEntryProps) {
  const { t, formatNumber } = useI18n();
  const meta = readAssistantMeta(entry);
  const text = assistantText(entry);
  const calls = readToolCalls(entry);
  const usage = usageRows(meta.usage);
  // A call whose result entry is in the transcript is rendered by that entry.
  // Only a call that never produced one keeps a compact waiting chip here.
  // A call awaiting approval is shown by its approval block, not a chip.
  const pendingCalls = calls.filter(
    (call) => !toolResults.has(call.id) && !approvalCallIds?.has(call.id),
  );

  let body: ReactNode = null;
  if (text.length > 0) {
    body = (
      <div className="chat-turn__bubble">
        <MarkdownBody
          markdown={text}
          memoryTitles={memoryTitles}
          onOpenCitation={onOpenCitation}
        />
      </div>
    );
  } else if (
    pendingCalls.length === 0 &&
    !hasToolStep &&
    !meta.error &&
    calls.length === 0
  ) {
    body = (
      <p className="chat-turn__silent">{t("chat.assistant.silent")}</p>
    );
  }

  return (
    <article className="chat-turn chat-turn--agent">
      <header className="chat-turn__author">
        <ReplyAuthor speaker={entry.speaker} />
        <span className="chat-turn__meta">
          {[meta.provider, meta.model]
            .filter((item): item is string => Boolean(item))
            .join(" · ")}
        </span>
        {meta.step === null ? null : (
          <span className="chat-turn__step">
            {t("chat.timeline.step", { step: meta.step })}
          </span>
        )}
        <Badge
          tone={finishReasonTone(meta.finishReason)}
          title={meta.finishReason ?? undefined}
        >
          {meta.finishReason
            ? finishReasonLabel(meta.finishReason, t)
            : t("chat.common.recorded")}
        </Badge>
        {action}
      </header>

      {pendingCalls.length > 0 ? (
        <div className="chat-tool-flow">
          {pendingCalls.map((call, index) => {
            const programSteps = pausedProgramSteps(
              call,
              toolResults,
              approvalCallIds,
            );
            return programSteps ? (
              <RunCodeStepCard
                key={call.id}
                meta={{
                  tool: call.name,
                  status: AWAITING_APPROVAL,
                  errorCode: null,
                  durationMs: null,
                  arguments: call.arguments,
                  resource: null,
                  data: null,
                  detail: null,
                }}
                programSteps={programSteps}
                step={meta.step}
                callId={call.id}
                selected={selectedTraceId === call.id}
                onSelect={onSelectTrace}
              />
            ) : (
              <ToolCallCard
                key={call.id}
                call={call}
                result={toolResults.get(call.id)?.meta ?? null}
                index={index}
                selected={selectedTraceId === call.id}
                onSelect={onSelectTrace}
              />
            );
          })}
        </div>
      ) : null}

      <ThinkingBlock
        text={meta.reasoning}
        tokens={meta.reasoningTokens}
        durationMs={meta.reasoningMs}
        pinKey={thinkingPinKey(entry.by_run_id, meta.reasoning)}
        truncated={meta.reasoningTruncated}
        originalChars={meta.reasoningChars}
      />

      <ToolStatusBlock status={entry.tool_status} />

      {body}

      {copyAction ? (
        <div className="chat-turn__copy">{copyAction}</div>
      ) : null}

      {meta.truncated ? (
        <p className="chat-turn__truncated">
          <Icon name="info" size={12} />
          {t(
            continued
              ? "chat.assistant.truncatedContinued"
              : "chat.assistant.truncated",
          )}
        </p>
      ) : null}

      {meta.error ? (
        <FailureCard
          code={meta.error.code}
          detail={meta.error.detail}
          provider={meta.error.provider}
          recovery={meta.error.recovery}
        />
      ) : null}

      {usage.length > 0 ? (
        <dl className="chat-turn__usage">
          {usage.map((row) => (
            <div key={row.key}>
              <dt>{t(USAGE_LABEL_KEYS[row.key])}</dt>
              <dd>{formatNumber(row.value)}</dd>
            </div>
          ))}
        </dl>
      ) : null}
    </article>
  );
}
