import { useRef, useState, type ReactNode } from "react";

import { CopyButton, selectNodeText } from "../../component/CopyButton";
import { useI18n } from "../../i18n";
import {
  fullValueText,
  omittedChars,
  storageTruncations,
  type StorageTruncation,
} from "../tool-raw";
import type { JsonRecord } from "../types";

/**
 * A disclosure that mounts its body only after the reader first opens it, so
 * a long transcript of large results costs nothing until someone looks.
 */
export function LazyDetails({
  summary,
  className,
  children,
}: {
  readonly summary: ReactNode;
  readonly className?: string;
  readonly children: () => ReactNode;
}) {
  const [opened, setOpened] = useState(false);
  return (
    <details
      className={className}
      onToggle={(event) => {
        if (event.currentTarget.open) {
          setOpened(true);
        }
      }}
    >
      <summary>{summary}</summary>
      {opened ? children() : null}
    </details>
  );
}

/** Says, per marker, how much of a value was cut before it was saved. */
export function StorageTruncationNotes({
  truncations,
}: {
  readonly truncations: readonly StorageTruncation[];
}) {
  const { t, formatNumber } = useI18n();
  if (truncations.length === 0) {
    return null;
  }
  return (
    <ul className="chat-full-record__truncations" role="note">
      {truncations.map((truncation, index) => {
        const omitted = omittedChars(truncation);
        const text =
          omitted !== null &&
          truncation.limitChars !== null &&
          truncation.originalChars !== null
            ? t("chat.fullRecord.truncatedCounted", {
                omitted: formatNumber(omitted),
                original: formatNumber(truncation.originalChars),
                limit: formatNumber(truncation.limitChars),
              })
            : t("chat.fullRecord.truncatedUnknown");
        return (
          <li key={index}>
            {text}
            {truncation.reason ? <code>{truncation.reason}</code> : null}
          </li>
        );
      })}
    </ul>
  );
}

/**
 * A copy control for one block of long text. It always copies `value`, the
 * complete source string, never the rendered DOM; when the browser blocks
 * both clipboard paths it selects the block's own text for a manual copy.
 */
export function TextCopyButton({
  value,
  label,
  target,
}: {
  readonly value: string;
  readonly label: string;
  readonly target: { readonly current: Node | null };
}) {
  const { t } = useI18n();
  return (
    <CopyButton
      value={value}
      label={label}
      iconOnly
      className="chat-full-record__copy"
      failedMessage={t("core.copy.failedSelected")}
      onFailed={() => {
        selectNodeText(target.current);
      }}
    />
  );
}

/**
 * Full, scrollable, selectable plain text with a copy control; React escapes
 * it and nothing is shortened. The box is focusable so a keyboard reader can
 * scroll it, and it never traps the outer chat scroll at its ends.
 */
export function FullTextBlock({
  text,
  label,
  copyLabel,
}: {
  readonly text: string;
  readonly label: string;
  readonly copyLabel: string;
}) {
  const ref = useRef<HTMLPreElement>(null);
  return (
    <div className="chat-full-record__block">
      <div className="chat-full-record__toolbar">
        <TextCopyButton value={text} label={copyLabel} target={ref} />
      </div>
      <pre
        ref={ref}
        className="chat-full-record__text"
        tabIndex={0}
        role="region"
        aria-label={label}
      >
        {text}
      </pre>
    </div>
  );
}

/** A failed step's error detail: complete, scrollable, and copyable. */
export function ToolErrorDetail({ detail }: { readonly detail: string }) {
  const { t } = useI18n();
  const ref = useRef<HTMLParagraphElement>(null);
  return (
    <div className="chat-tool-step__error-detail">
      <div className="chat-tool-step__error-head">
        <strong>{t("chat.timeline.errorDetail")}</strong>
        <TextCopyButton
          value={detail}
          label={t("chat.fullRecord.copyError")}
          target={ref}
        />
      </div>
      <p ref={ref}>{detail}</p>
    </div>
  );
}

/**
 * Copies every argument of a tool call as pretty JSON, the exact values the
 * agent sent, whatever the rendered list shows.
 */
export function ToolArgumentsCopy({
  args,
  target,
}: {
  readonly args: JsonRecord;
  readonly target: { readonly current: Node | null };
}) {
  const { t } = useI18n();
  return (
    <div className="chat-full-record__toolbar">
      <TextCopyButton
        value={fullValueText(args)}
        label={t("chat.fullRecord.copyArguments")}
        target={target}
      />
    </div>
  );
}

/**
 * The complete stored tool result and its structured record.
 *
 * `raw` is the provider-facing text the agent received, read from the saved
 * entry. A live step has no saved entry yet, so it says so instead of
 * implying the interface record is the whole result.
 */
export function ToolFullRecord({
  raw,
  data,
}: {
  readonly raw: string | null | undefined;
  readonly data: JsonRecord | null;
}) {
  const { t, formatNumber } = useI18n();
  return (
    <div className="chat-full-record">
      <LazyDetails
        className="chat-full-record__section"
        summary={
          <>
            <span>{t("chat.fullRecord.result")}</span>
            {raw ? (
              <span className="chat-full-record__count">
                {t("chat.fullRecord.chars", {
                  count: formatNumber(raw.length),
                })}
              </span>
            ) : null}
          </>
        }
      >
        {() =>
          raw ? (
            <>
              <StorageTruncationNotes truncations={storageTruncations(raw)} />
              <FullTextBlock
                text={raw}
                label={t("chat.fullRecord.result")}
                copyLabel={t("chat.fullRecord.copyResult")}
              />
            </>
          ) : (
            <p className="chat-full-record__note">
              {t("chat.fullRecord.resultPending")}
            </p>
          )
        }
      </LazyDetails>
      {data ? (
        <LazyDetails
          className="chat-full-record__section"
          summary={<span>{t("chat.fullRecord.record")}</span>}
        >
          {() => (
            <>
              <p className="chat-full-record__note">
                {t("chat.fullRecord.recordNote")}
              </p>
              <FullTextBlock
                text={fullValueText(data)}
                label={t("chat.fullRecord.record")}
                copyLabel={t("chat.fullRecord.copyRecord")}
              />
            </>
          )}
        </LazyDetails>
      ) : null}
    </div>
  );
}
