import { useId, useRef, useState } from "react";

import { Badge } from "../../component/Badge";
import { Icon } from "../../component/Icon";
import { useI18n } from "../../i18n";
import {
  clipLines,
  lookedUpTools,
  programToolCalls,
  readRunCodeStep,
  type RunCodeStep,
  runCodePhase,
  runCodeSummary,
} from "../run-code-step";
import type { ToolResultMeta } from "../types";
import { CodeBlock } from "./CodeBlock";
import { TextCopyButton, ToolFullRecord } from "./ToolFullRecord";
import { toolStatusLabel, toolStatusTone } from "./status";

interface RunCodeStepCardProps {
  readonly meta: ToolResultMeta;
  /** The steps the program recorded, lookups included, in the order they ran. */
  readonly programSteps?: readonly ToolResultMeta[];
  readonly step?: number | null;
  readonly entryId?: number | null;
  readonly callId?: string | null;
  readonly selected?: boolean;
  readonly onSelect?: (callId: string) => void;
}

const NO_STEPS: readonly ToolResultMeta[] = [];

/** One block of program text, clipped to its first lines until asked for all. */
function ClippedBlock({
  label,
  text,
  showAllLabel,
}: {
  readonly label: string;
  readonly text: string;
  readonly showAllLabel: string;
}) {
  const { t } = useI18n();
  const [all, setAll] = useState(false);
  const clipped = clipLines(text);
  return (
    <section className="chat-run-code__section">
      <p className="chat-run-code__label">{label}</p>
      <pre className="chat-run-code__pre" tabIndex={0} aria-label={label}>
        {all || !clipped.clipped ? text : `${clipped.text}\n…`}
      </pre>
      {clipped.clipped ? (
        <button
          type="button"
          className="chat-run-code__more"
          aria-expanded={all}
          onClick={() => setAll((value) => !value)}
        >
          {all ? t("chat.runCode.showLess") : showAllLabel}
        </button>
      ) : null}
    </section>
  );
}

/** The open card: what the program looked up, its code, output, and value. */
function RunCodeBody({
  id,
  meta,
  content,
  lookedUp,
  empty,
  step,
  entryId,
}: {
  readonly id: string;
  readonly meta: ToolResultMeta;
  readonly content: RunCodeStep;
  readonly lookedUp: readonly string[];
  readonly empty: boolean;
  readonly step: number | null;
  readonly entryId: number | null;
}) {
  const { t, tp } = useI18n();
  const codeRef = useRef<HTMLPreElement>(null);
  return (
    <div className="chat-run-code__body" id={id}>
      {lookedUp.length > 0 ? (
        <p className="chat-run-code__note">
          {tp("chat.runCode.lookedUp", lookedUp.length, {
            tools: lookedUp.join(t("chat.runCode.listSeparator")),
          })}
        </p>
      ) : null}

      {content.code ? (
        <section className="chat-run-code__section">
          <div className="chat-run-code__label-row">
            <p className="chat-run-code__label">{t("chat.runCode.code")}</p>
            <TextCopyButton
              value={content.code}
              label={t("chat.runCode.copyCode")}
              target={codeRef}
            />
          </div>
          <CodeBlock
            ref={codeRef}
            code={content.code}
            language="python"
            label={t("chat.runCode.code")}
          />
        </section>
      ) : null}

      {content.output ? (
        <ClippedBlock
          label={t("chat.runCode.output")}
          text={content.output}
          showAllLabel={t("chat.runCode.showAllOutput")}
        />
      ) : null}
      {content.outputTruncated ? (
        <p className="chat-run-code__note">{t("chat.runCode.outputTruncated")}</p>
      ) : null}

      {content.result !== null ? (
        <ClippedBlock
          label={t("chat.runCode.result")}
          text={content.result}
          showAllLabel={t("chat.runCode.showAllResult")}
        />
      ) : null}

      {content.error !== null ? (
        <section className="chat-run-code__section">
          <p className="chat-run-code__label">{t("chat.runCode.error")}</p>
          <pre className="chat-run-code__pre is-error" tabIndex={0}>
            {content.error}
          </pre>
        </section>
      ) : null}

      {empty ? <p className="chat-run-code__note">{t("chat.runCode.noOutput")}</p> : null}

      <p className="chat-result__meta chat-tool-step__meta">
        {step !== null ? <span>{t("chat.timeline.step", { step })}</span> : null}
        {entryId !== null ? (
          <span>{t("chat.tool.entry", { id: entryId })}</span>
        ) : null}
        {meta.errorCode ? (
          <span className="chat-result__error-code">
            {t("chat.timeline.errorCode", { code: meta.errorCode })}
          </span>
        ) : null}
      </p>

      <details className="chat-tool-step__details">
        <summary className="chat-tool-step__details-summary">
          <span className="chat-tool-step__details-label">
            {t("chat.timeline.details")}
          </span>
        </summary>
        <div className="chat-tool-step__details-body">
          <ToolFullRecord raw={meta.rawResult} data={meta.data} />
        </div>
      </details>
    </div>
  );
}

/**
 * One `run_code` step as a single summary row ("Tool call script · 2 tool
 * calls"), the way chat apps show a code run: the program, what it printed,
 * and its value sit behind the row, open only while it runs.
 * The tools it called are not inside: they follow the card as ordinary rows.
 */
export function RunCodeStepCard({
  meta,
  programSteps = NO_STEPS,
  step = null,
  entryId = null,
  callId = null,
  selected = false,
  onSelect,
}: RunCodeStepCardProps) {
  const { t, tp } = useI18n();
  const bodyId = useId();
  const content = readRunCodeStep(meta);
  const phase = runCodePhase(meta.status, programSteps);
  const toolCalls = programToolCalls(programSteps).length;
  const lookedUp = lookedUpTools(programSteps);
  // Open only while it runs; a finished, failed, or paused run folds to its
  // row and opens when the reader asks. The reader's own toggle wins until
  // the phase changes again.
  const defaultOpen = phase === "running";
  const [toggle, setToggle] = useState<{ phase: string; open: boolean } | null>(null);
  const open = toggle !== null && toggle.phase === phase ? toggle.open : defaultOpen;
  const empty =
    (phase === "failed" || phase === "done") &&
    content.output.length === 0 &&
    content.result === null &&
    content.error === null;
  const className = [
    "chat-result",
    "chat-tool-step",
    "chat-run-code",
    selected ? "is-active" : null,
    phase === "failed" ? "is-error" : null,
  ]
    .filter(Boolean)
    .join(" ");
  return (
    <article
      className={className}
      aria-busy={phase === "running" || undefined}
      data-call-id={callId ?? undefined}
    >
      <header className="chat-run-code__row">
        <button
          type="button"
          className="chat-run-code__toggle"
          aria-expanded={open}
          aria-controls={open ? bodyId : undefined}
          onClick={() => setToggle({ phase, open: !open })}
        >
          <span className="chat-run-code__mark" aria-hidden="true">
            {phase === "running" ? (
              <span className="chat-pulse" />
            ) : (
              <Icon name="command" size={13} />
            )}
          </span>
          <span className="chat-run-code__title">
            {runCodeSummary(phase, toolCalls, t, tp)}
          </span>
          <Icon
            name="chevron-down"
            size={12}
            className={open ? "chat-run-code__chevron is-open" : "chat-run-code__chevron"}
          />
        </button>
        <span className="chat-tool-step__badges">
          <Badge tone={toolStatusTone(meta.status)}>
            {toolStatusLabel(meta.status, t, t("chat.common.recorded"))}
          </Badge>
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

      {open ? (
        <RunCodeBody
          id={bodyId}
          meta={meta}
          content={content}
          lookedUp={lookedUp}
          empty={empty}
          step={step}
          entryId={entryId}
        />
      ) : null}
    </article>
  );
}
