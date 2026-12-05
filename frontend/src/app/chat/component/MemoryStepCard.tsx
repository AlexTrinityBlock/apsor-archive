import { Badge } from "../../component/Badge";
import { Icon } from "../../component/Icon";
import { MemoryReferenceCopy } from "../../component/memory/MemoryReferenceCopy";
import { MemorySubjectBadge } from "../../component/memory/MemorySubjectBadge";
import { toolMemorySubject } from "../../component/memory/subject";
import type { MemorySubjectView } from "../../../lib/library-url";
import { useI18n, type TranslationKey } from "../../i18n";
import type { BadgeTone } from "../../type/ui";
import type { JsonRecord, ToolResultMeta } from "../types";
import { isRecord, numberValue, stringValue } from "../types";
import { CitationChip } from "./CitationChip";
import { ToolErrorDetail, ToolFullRecord } from "./ToolFullRecord";

const VISIBLE_TEXT_LIMIT = 320;

/** Where one memory write stands, read from its tool status and error code. */
export type MemoryStepState = "saving" | "saved" | "declined" | "failed";

export function memoryStepState(
  status: string | null,
  errorCode: string | null,
): MemoryStepState {
  const normalized = status?.toLowerCase() ?? "";
  if (normalized === "running" || normalized === "pending" || normalized === "") {
    return "saving";
  }
  if (normalized === "ok" || normalized === "success" || normalized === "completed") {
    return "saved";
  }
  return errorCode === "memory_rejected" ? "declined" : "failed";
}

function idList(value: unknown): number[] {
  if (!Array.isArray(value)) {
    return [];
  }
  return value.flatMap((item) => {
    const id = numberValue(item);
    return id === null ? [] : [id];
  });
}

interface MemoryStepContent {
  readonly deprecating: boolean;
  readonly title: string | null;
  readonly memoryId: number | null;
  readonly text: string;
  readonly retiredIds: readonly number[];
  /** Titles the result carried for retired memories, by id. */
  readonly retiredTitles: Readonly<Record<number, string>>;
  /** Whose memory the call wrote: the person's or the agent's own. */
  readonly subject: MemorySubjectView;
}

function titlesById(value: unknown): Record<number, string> {
  const titles: Record<number, string> = {};
  if (!Array.isArray(value)) {
    return titles;
  }
  for (const item of value) {
    if (!isRecord(item)) {
      continue;
    }
    const id = numberValue(item.memory_id);
    const title = stringValue(item.title);
    if (id !== null && title) {
      titles[id] = title;
    }
  }
  return titles;
}

/** The memory text and ids, from the saved result or the approved arguments. */
export function readMemoryStep(
  args: JsonRecord | null,
  data: JsonRecord | null,
): MemoryStepContent {
  const memory = isRecord(data?.memory) ? data.memory : null;
  const argumentText = stringValue(args?.content) ?? "";
  const deprecating =
    stringValue(data?.mode) === "deprecate" ||
    (data?.mode === undefined && argumentText.trim().length === 0);
  const retired = idList(data?.memory_ids);
  return {
    deprecating,
    title: stringValue(memory?.title),
    memoryId: numberValue(memory?.memory_id) ?? numberValue(data?.memory_id),
    text: stringValue(memory?.content) ?? argumentText,
    retiredIds:
      retired.length > 0 ? retired : idList(args?.supersedes),
    retiredTitles: titlesById(data?.deprecated),
    subject: toolMemorySubject(args, data),
  };
}

const TITLE_KEYS: Readonly<Record<MemoryStepState, TranslationKey>> = {
  saving: "chat.memoryStep.saving",
  saved: "chat.memoryStep.saved",
  declined: "chat.memoryStep.notSaved",
  failed: "chat.memoryStep.notSaved",
};

const RETIRE_TITLE_KEYS: Readonly<Record<MemoryStepState, TranslationKey>> = {
  saving: "chat.memoryStep.retiring",
  saved: "chat.memoryStep.retired",
  declined: "chat.memoryStep.notRetired",
  failed: "chat.memoryStep.notRetired",
};

const BADGE_KEYS: Readonly<Record<MemoryStepState, TranslationKey>> = {
  saving: "chat.memoryStep.badgeSaving",
  saved: "chat.memoryStep.badgeSaved",
  declined: "chat.memoryStep.badgeDeclined",
  failed: "chat.memoryStep.badgeFailed",
};

const BADGE_TONES: Readonly<Record<MemoryStepState, BadgeTone>> = {
  saving: "ochre",
  saved: "moss",
  declined: "neutral",
  failed: "vermilion",
};

/**
 * The memories a retirement touches, each with its reference copy control.
 * Shared by the memory step and the approval card.
 */
export function MemoryIdList({ ids }: { readonly ids: readonly number[] }) {
  const { t } = useI18n();
  if (ids.length === 0) {
    return <p className="chat-memory-step__ids">{t("chat.approval.noMemoryId")}</p>;
  }
  return (
    <ul className="chat-memory-step__ids">
      {ids.map((id) => (
        <li key={id} className="memory-ref-inline">
          <code>{t("chat.approval.crystalId", { id })}</code>
          <MemoryReferenceCopy memoryId={id} />
        </li>
      ))}
    </ul>
  );
}

/**
 * Saved or retired memories as memory chips, the same family as the memory
 * citations in an answer. Each chip opens the reader for the right subject,
 * and each keeps its `[memory:id]` copy control beside it.
 */
export function MemoryChipList({
  ids,
  titles = {},
  subject,
}: {
  readonly ids: readonly number[];
  readonly titles?: Readonly<Record<number, string>>;
  readonly subject: MemorySubjectView;
}) {
  const { t } = useI18n();
  if (ids.length === 0) {
    return <p className="chat-memory-step__ids">{t("chat.approval.noMemoryId")}</p>;
  }
  return (
    <ul className="chat-memory-step__chips">
      {ids.map((id) => (
        <li key={id} className="memory-ref-inline">
          <CitationChip
            token={{ kind: "memory", id, chunk: null }}
            memoryTitle={titles[id] ?? null}
            memorySubject={subject}
          />
          <MemoryReferenceCopy memoryId={id} />
        </li>
      ))}
    </ul>
  );
}

/** The memory text, or the ids a retirement touched. */
function MemoryStepBody({
  state,
  content,
}: {
  readonly state: MemoryStepState;
  readonly content: MemoryStepContent;
}) {
  const { t } = useI18n();
  const visible =
    content.text.length > VISIBLE_TEXT_LIMIT
      ? `${content.text.slice(0, VISIBLE_TEXT_LIMIT - 1).trimEnd()}…`
      : content.text;
  return (
    <>
      {content.deprecating ? (
        <MemoryChipList
          ids={content.retiredIds}
          titles={content.retiredTitles}
          subject={content.subject}
        />
      ) : (
        <>
          {state === "saved" && content.memoryId !== null ? (
            <MemoryChipList
              ids={[content.memoryId]}
              titles={content.title ? { [content.memoryId]: content.title } : {}}
              subject={content.subject}
            />
          ) : null}
          {state === "saved" && content.retiredIds.length > 0 ? (
            <div className="chat-memory-step__replaces">
              <span className="chat-memory-step__label">
                {t("chat.memoryStep.replaces")}
              </span>
              <MemoryChipList
                ids={content.retiredIds}
                titles={content.retiredTitles}
                subject={content.subject}
              />
            </div>
          ) : null}
          {visible.length > 0 ? (
            <p className="chat-memory-step__text">{visible}</p>
          ) : null}
          {content.text.length > visible.length ? (
            <details className="chat-tool-step__more">
              <summary>{t("chat.timeline.fullPreview")}</summary>
              <p className="chat-memory-step__text">{content.text}</p>
            </details>
          ) : null}
        </>
      )}
    </>
  );
}

/** One quiet line for a pending, declined, or failed write; none on success. */
function MemoryStepNote({ state }: { readonly state: MemoryStepState }) {
  const { t } = useI18n();
  return (
    <>
      {state === "saving" ? (
        <p className="chat-memory-step__note" role="status">
          <span className="chat-pulse" aria-hidden="true" />
          {t("chat.memoryStep.savingNote")}
        </p>
      ) : null}
      {state === "failed" ? (
        <p className="chat-memory-step__note is-error" role="status">
          <Icon name="info" size={13} />
          {t("chat.memoryStep.failedNote")}
        </p>
      ) : null}
      {state === "declined" ? (
        <p className="chat-memory-step__note">
          {t("chat.memoryStep.declinedNote")}
        </p>
      ) : null}
    </>
  );
}

/** Step, entry, call id, and error detail, collapsed like every tool step. */
function MemoryStepDetails({
  state,
  meta,
  step,
  entryId,
  callId,
}: {
  readonly state: MemoryStepState;
  readonly meta: ToolResultMeta;
  readonly step: number | null;
  readonly entryId: number | null;
  readonly callId: string | null;
}) {
  const { t } = useI18n();
  const detail = meta.detail ?? stringValue(meta.data?.detail);
  return (
    <details className="chat-tool-step__details">
      <summary className="chat-tool-step__details-summary">
        <span className="chat-tool-step__details-label">
          {t("chat.timeline.details")}
        </span>
      </summary>
      <div className="chat-tool-step__details-body">
        <p className="chat-result__meta chat-tool-step__meta">
          {step !== null ? (
            <span>{t("chat.timeline.step", { step })}</span>
          ) : null}
          {entryId !== null ? (
            <span>{t("chat.tool.entry", { id: entryId })}</span>
          ) : null}
          {callId ? (
            <span className="chat-tool-step__call" title={callId}>
              {t("chat.timeline.callId", { id: callId })}
            </span>
          ) : null}
          {meta.errorCode ? (
            <span className="chat-result__error-code">
              {t("chat.timeline.errorCode", { code: meta.errorCode })}
            </span>
          ) : null}
        </p>
        {state === "failed" && detail ? (
          <ToolErrorDetail detail={detail} />
        ) : null}
        <ToolFullRecord raw={meta.rawResult} data={meta.data} />
      </div>
    </details>
  );
}

interface MemoryStepCardProps {
  readonly meta: ToolResultMeta;
  readonly step?: number | null;
  readonly entryId?: number | null;
  readonly callId?: string | null;
  readonly selected?: boolean;
  readonly onSelect?: (callId: string) => void;
}

/**
 * One memory write in the chat, in stream order with the other tool steps.
 *
 * It reads as a single short block: what is being remembered and whether it
 * landed. A pending write is a quiet "saving" state; success adds nothing
 * more. A failed write says so in the block and notes that the agent received
 * the same failure as its tool result, with the detail kept in the disclosure.
 */
export function MemoryStepCard({
  meta,
  step = null,
  entryId = null,
  callId = null,
  selected = false,
  onSelect,
}: MemoryStepCardProps) {
  const { t } = useI18n();
  const state = memoryStepState(meta.status, meta.errorCode);
  const content = readMemoryStep(meta.arguments, meta.data);
  const className = [
    "chat-result",
    "chat-tool-step",
    "chat-memory-step",
    `is-${state}`,
    selected ? "is-active" : null,
    state === "failed" ? "is-error" : null,
  ]
    .filter(Boolean)
    .join(" ");

  return (
    <article
      className={className}
      aria-busy={state === "saving" || undefined}
      data-call-id={callId ?? undefined}
    >
      <header className="chat-result__head chat-tool-step__head">
        <span className="chat-result__mark" aria-hidden="true">
          <Icon name={content.deprecating ? "history" : "memory"} size={15} />
        </span>
        <div className="chat-result__heading">
          <p className="eyebrow">{t("chat.memoryStep.eyebrow")}</p>
          <h3>
            {t(
              content.deprecating
                ? RETIRE_TITLE_KEYS[state]
                : TITLE_KEYS[state],
            )}
          </h3>
        </div>
        <span className="chat-tool-step__badges">
          <MemorySubjectBadge origin={content.subject} />
          <Badge tone={BADGE_TONES[state]}>{t(BADGE_KEYS[state])}</Badge>
        </span>
        {callId && onSelect ? (
          <button
            type="button"
            className="chat-tool-step__inspect"
            onClick={() => onSelect(callId)}
            aria-pressed={selected}
            title={t("chat.tool.inspect")}
          >
            <Icon name="command" size={11} />
            {t("chat.timeline.inspect")}
          </button>
        ) : null}
      </header>

      <MemoryStepBody state={state} content={content} />
      <MemoryStepNote state={state} />
      <MemoryStepDetails
        state={state}
        meta={meta}
        step={step}
        entryId={entryId}
        callId={callId}
      />
    </article>
  );
}
