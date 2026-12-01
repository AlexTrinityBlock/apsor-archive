import { useState, type ReactNode } from "react";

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

/** Full, scrollable plain text; React escapes it, nothing is shortened. */
export function FullTextBlock({ text }: { readonly text: string }) {
  return <pre className="chat-full-record__text">{text}</pre>;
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
              <FullTextBlock text={raw} />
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
              <FullTextBlock text={fullValueText(data)} />
            </>
          )}
        </LazyDetails>
      ) : null}
    </div>
  );
}
