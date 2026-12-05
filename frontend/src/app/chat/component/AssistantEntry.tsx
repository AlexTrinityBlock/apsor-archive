import type { ReactNode } from "react";

import { Badge } from "../../component/Badge";
import { Icon } from "../../component/Icon";
import type { AgentEntrySchema } from "../../generated-apis-types/schemas";
import { useI18n, type TranslationKey } from "../../i18n";
import {
  assistantText,
  readAssistantMeta,
  readToolCalls,
  type CitationToken,
  type ToolResultInfo,
} from "../types";
import { MarkdownBody } from "./MarkdownBody";
import { FailureHeadline, ProviderErrorBlock } from "./ProviderErrorBlock";
import { isFailureCategory } from "../provider-error";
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
}

type UsageKey =
  | "prompt"
  | "completion"
  | "total"
  | "reasoning"
  | "cacheHit"
  | "cacheMiss";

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
          {pendingCalls.map((call, index) => (
            <ToolCallCard
              key={call.id}
              call={call}
              result={toolResults.get(call.id)?.meta ?? null}
              index={index}
              selected={selectedTraceId === call.id}
              onSelect={onSelectTrace}
            />
          ))}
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

      {meta.error ? (
        <div className="chat-turn__error" role="status">
          <Icon name="info" size={15} />
          <div>
            {isFailureCategory(meta.error.code) ? (
              <FailureHeadline code={meta.error.code} fallbackTitle={null} />
            ) : (
              <>
                <strong>{meta.error.code}</strong>
                <p>{meta.error.detail}</p>
              </>
            )}
            {meta.error.recovery ? (
              <p className="chat-turn__recovered">
                {t(
                  meta.error.recovery === "compaction"
                    ? "chat.failure.recovered"
                    : "chat.failure.retried",
                )}
              </p>
            ) : null}
            <ProviderErrorBlock
              details={meta.error.provider}
              serverDetail={
                isFailureCategory(meta.error.code) ? meta.error.detail : null
              }
            />
          </div>
        </div>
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
