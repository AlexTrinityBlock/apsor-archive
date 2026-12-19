import type { ReactNode } from "react";

import { Badge } from "../../component/Badge";
import { Icon } from "../../component/Icon";
import { useI18n } from "../../i18n";
import { readRunCodeStep } from "../run-code-step";
import type { ToolResultMeta } from "../types";
import { ToolFullRecord } from "./ToolFullRecord";
import { isToolFailure, toolStatusLabel, toolStatusTone } from "./status";

interface RunCodeStepCardProps {
  readonly meta: ToolResultMeta;
  readonly step?: number | null;
  readonly entryId?: number | null;
  readonly callId?: string | null;
  readonly selected?: boolean;
  readonly onSelect?: (callId: string) => void;
  /** The program's own tool steps, rendered as their usual cards. */
  readonly children?: ReactNode;
}

/**
 * One `run_code` step: the program (collapsed), what it printed, its final
 * value or its error, and the tool calls it made as ordinary nested cards.
 */
export function RunCodeStepCard({
  meta,
  step = null,
  entryId = null,
  callId = null,
  selected = false,
  onSelect,
  children,
}: RunCodeStepCardProps) {
  const { t, formatNumber } = useI18n();
  const content = readRunCodeStep(meta);
  const failed = isToolFailure(meta.status);
  const running =
    meta.status?.toLowerCase() === "running" ||
    meta.status?.toLowerCase() === "pending";
  const empty =
    !running &&
    content.output.length === 0 &&
    content.result === null &&
    content.error === null;
  const className = [
    "chat-result",
    "chat-tool-step",
    "chat-run-code",
    selected ? "is-active" : null,
    failed ? "is-error" : null,
  ]
    .filter(Boolean)
    .join(" ");
  return (
    <article
      className={className}
      aria-busy={running || undefined}
      data-call-id={callId ?? undefined}
    >
      <header className="chat-result__head chat-tool-step__head">
        <span className="chat-result__mark" aria-hidden="true">
          <Icon name="command" size={15} />
        </span>
        <div className="chat-result__heading">
          <p className="eyebrow">{t("chat.timeline.toolStep")}</p>
          <h3>{t("chat.runCode.label")}</h3>
        </div>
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

      <p className="chat-result__meta chat-tool-step__meta">
        {step !== null ? <span>{t("chat.timeline.step", { step })}</span> : null}
        {entryId !== null ? (
          <span>{t("chat.tool.entry", { id: entryId })}</span>
        ) : null}
        {content.toolCalls !== null ? (
          <span>
            {t("chat.runCode.toolCalls", {
              count: formatNumber(content.toolCalls),
            })}
          </span>
        ) : null}
        {meta.errorCode ? (
          <span className="chat-result__error-code">
            {t("chat.timeline.errorCode", { code: meta.errorCode })}
          </span>
        ) : null}
      </p>

      {content.code ? (
        <details className="chat-run-code__section">
          <summary>{t("chat.runCode.code")}</summary>
          <pre className="chat-run-code__pre">
            <code>{content.code}</code>
          </pre>
        </details>
      ) : null}

      {content.output ? (
        <section className="chat-run-code__section">
          <p className="chat-run-code__label">{t("chat.runCode.output")}</p>
          <pre className="chat-run-code__pre">{content.output}</pre>
          {content.outputTruncated ? (
            <p className="chat-run-code__note">{t("chat.runCode.outputTruncated")}</p>
          ) : null}
        </section>
      ) : null}

      {content.result !== null ? (
        <section className="chat-run-code__section">
          <p className="chat-run-code__label">{t("chat.runCode.result")}</p>
          <pre className="chat-run-code__pre">{content.result}</pre>
        </section>
      ) : null}

      {content.error !== null ? (
        <section className="chat-run-code__section">
          <p className="chat-run-code__label">{t("chat.runCode.error")}</p>
          <pre className="chat-run-code__pre is-error">{content.error}</pre>
        </section>
      ) : null}

      {empty ? <p className="chat-run-code__note">{t("chat.runCode.noOutput")}</p> : null}

      {children ? (
        <section
          className="chat-run-code__steps chat-tool-flow"
          aria-label={t("chat.runCode.steps")}
        >
          {children}
        </section>
      ) : null}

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
    </article>
  );
}
