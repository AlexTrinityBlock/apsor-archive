import type { ReactNode } from "react";
import { Link } from "react-router-dom";

import { Badge } from "../../component/Badge";
import { Button } from "../../component/Button";
import { Icon } from "../../component/Icon";
import { useI18n, type Translate } from "../../i18n";
import { useChatArchived } from "../archived-context";
import { fileTypeLabel } from "../attachments";
import { useUrlDownload, type UrlDownloadLive } from "../hook/useUrlDownload";
import type { UrlDownloadSchema } from "../../generated-apis-types/schemas";
import type { ToolResultMeta } from "../types";
import { stringValue } from "../types";
import {
  downloadBadge,
  downloadErrorLine,
  downloadLibraryHref,
  downloadMetaParts,
  downloadMeter,
  downloadName,
  downloadState,
  hostOf,
  httpHref,
  isActiveDownload,
  readDownloadStep,
  redirectedHost,
  type DownloadMeter,
  type DownloadState,
  type MetaPart,
} from "../url-download";
import { UrlDownloadStages } from "./UrlDownloadStages";
import { PathText } from "./FilePathText";
import { ToolErrorDetail, ToolFullRecord } from "./ToolFullRecord";

interface UrlDownloadCardProps {
  readonly meta: ToolResultMeta;
  readonly step?: number | null;
  readonly entryId?: number | null;
  readonly callId?: string | null;
  readonly selected?: boolean;
  readonly onSelect?: (callId: string) => void;
}

function partText(part: MetaPart, t: Translate): string {
  return part.key ? t(part.key, part.vars) : (part.text ?? "");
}

/** The source host as an outbound link (http/https only), and where it redirected. */
function Source({ url, redirected }: { readonly url: string | null; readonly redirected: string | null }) {
  const { t } = useI18n();
  const host = hostOf(url);
  const href = httpHref(url);
  return (
    <dd>
      {href && host ? (
        <a
          className="url-download__host"
          href={href}
          target="_blank"
          rel="noreferrer noopener"
          title={href}
          aria-label={t("chat.urlDownload.sourceAria", { host })}
        >
          <span className="url-download__host-text">{host}</span>
          <Icon name="external" size={11} />
        </a>
      ) : (
        <code className="chat-file-approval__path">{url ?? ""}</code>
      )}
      {redirected ? (
        <span className="url-download__via">
          {t("chat.urlDownload.redirected", { host: redirected })}
        </span>
      ) : null}
    </dd>
  );
}

/**
 * One `download_url` call in the chat: where the file comes from and goes,
 * a live progress bar (determinate when the server sent a size, else
 * indeterminate with the bytes so far), Cancel while it runs, and a link into
 * the File library once the bytes are saved. Live and reloaded conversations
 * read the same download row through its SSE stream.
 */
export function UrlDownloadCard({
  meta,
  step = null,
  entryId = null,
  callId = null,
  selected = false,
  onSelect,
}: UrlDownloadCardProps) {
  const { t } = useI18n();
  const archived = useChatArchived();
  const downloadStep = readDownloadStep(meta);
  const live = useUrlDownload(downloadStep.downloadId);
  const row = live.row ?? downloadStep.snapshot;
  const state: DownloadState = downloadState(meta, row);
  const name = downloadName(row, downloadStep);
  const displayName = name ?? t("chat.urlDownload.untitled");
  const errorCode = row?.error_code ?? meta.errorCode;
  const failedLine =
    state === "failed" || state === "refused"
      ? downloadErrorLine(errorCode, downloadStep.maxBytes)
      : null;
  // Cancel acts on a row the server confirmed; a stale snapshot offers nothing.
  const canCancel =
    !archived && live.row !== null && (state === "queued" || state === "downloading");
  const action = (
    <DownloadAction
      state={state}
      canCancel={canCancel}
      live={live}
      name={displayName}
      libraryHref={downloadLibraryHref(row, downloadStep)}
    />
  );
  // The live region speaks only for changes seen live, never for a reload.
  const spoken = live.announcement ? t(live.announcement, { name: displayName }) : "";

  return (
    <article
      className={cardClass(state, selected)}
      aria-busy={isActiveDownload(state) || undefined}
      data-call-id={callId ?? undefined}
    >
      <DownloadHeader
        state={state}
        name={name}
        displayName={displayName}
        callId={callId}
        selected={selected}
        onSelect={onSelect}
      />
      <DownloadFacts
        url={row?.url || downloadStep.url}
        targetPath={row?.target_path || downloadStep.path}
        redirected={redirectedHost(row)}
      />
      {row ? (
        <DownloadMeterBlock state={state} row={row} live={live} name={displayName} action={action} />
      ) : (
        action
      )}
      <DownloadNote state={state} failedLine={failedLine} />
      <span className="visually-hidden" role="status" aria-live="polite">
        {spoken}
      </span>
      <DownloadDetails
        meta={meta}
        row={row}
        state={state}
        step={step}
        entryId={entryId}
        callId={callId}
        errorCode={errorCode}
        url={row?.url || downloadStep.url}
      />
    </article>
  );
}

function cardClass(state: DownloadState, selected: boolean): string {
  return [
    "chat-result",
    "chat-tool-step",
    "url-download",
    `is-${state}`,
    selected ? "is-active" : null,
    state === "failed" || state === "refused" ? "is-error" : null,
    state === "canceled" || state === "declined" ? "url-download--muted" : null,
  ]
    .filter(Boolean)
    .join(" ");
}

function DownloadHeader({
  state,
  name,
  displayName,
  callId,
  selected,
  onSelect,
}: {
  readonly state: DownloadState;
  readonly name: string | null;
  readonly displayName: string;
  readonly callId: string | null;
  readonly selected: boolean;
  readonly onSelect?: (callId: string) => void;
}) {
  const { t } = useI18n();
  const badge = downloadBadge(state);
  return (
    <header className="chat-result__head chat-tool-step__head">
      <span className="chat-result__mark" aria-hidden="true">
        <Icon name="arrow-down" size={15} />
      </span>
      <div className="chat-result__heading">
        <p className="eyebrow">{t("chat.urlDownload.label")}</p>
        <h3 className="url-download__title">
          <span className="url-download__kind" aria-hidden="true">
            {fileTypeLabel(name ?? "")}
          </span>
          <span className="url-download__name">{displayName}</span>
        </h3>
      </div>
      <span className="chat-tool-step__badges">
        <Badge tone={badge.tone}>{t(badge.key)}</Badge>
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
  );
}

function DownloadFacts({
  url,
  targetPath,
  redirected,
}: {
  readonly url: string | null;
  readonly targetPath: string | null;
  readonly redirected: string | null;
}) {
  const { t } = useI18n();
  if (!url && !targetPath) {
    return null;
  }
  return (
    <dl className="chat-file-approval__facts url-download__facts">
      {url ? (
        <div>
          <dt>{t("chat.urlDownload.from")}</dt>
          <Source url={url} redirected={redirected} />
        </div>
      ) : null}
      {targetPath ? (
        <div>
          <dt>{t("chat.urlDownload.to")}</dt>
          <dd>
            <PathText path={targetPath} />
          </dd>
        </div>
      ) : null}
    </dl>
  );
}

/** Cancel while it runs, Open in File library once the bytes are saved, else nothing. */
function DownloadAction({
  state,
  canCancel,
  live,
  name,
  libraryHref,
}: {
  readonly state: DownloadState;
  readonly canCancel: boolean;
  readonly live: UrlDownloadLive;
  readonly name: string;
  readonly libraryHref: string | null;
}) {
  const { t } = useI18n();
  if (canCancel) {
    return (
      <div className="url-download__actions">
        <Button
          variant="ghost"
          size="sm"
          className="url-download__cancel"
          onClick={live.cancel}
          disabled={live.canceling}
          aria-label={t("chat.urlDownload.cancelAria", { name })}
        >
          <Icon name="close" size={13} />
          {live.canceling ? t("chat.urlDownload.canceling") : t("chat.urlDownload.cancel")}
        </Button>
      </div>
    );
  }
  if ((state === "ingesting" || state === "ready") && libraryHref) {
    return (
      <div className="url-download__actions">
        <Link to={libraryHref} className="chat-trash-step__link">
          {t("chat.urlDownload.openLibrary")}
          <Icon name="arrow-right" size={12} />
        </Link>
      </div>
    );
  }
  return null;
}

function meterClass(meter: DownloadMeter, live: UrlDownloadLive, state: DownloadState): string {
  return [
    "url-download__meter",
    meter.indeterminate ? "is-indeterminate" : null,
    meter.indexing ? "is-indexing" : null,
    live.stale || (live.canceling && isActiveDownload(state)) ? "is-stale" : null,
    live.resetting ? "is-resetting" : null,
  ]
    .filter(Boolean)
    .join(" ");
}

/** Stage and percent, the bar, and the meta line with the action beside it. */
function DownloadMeterBlock({
  state,
  row,
  live,
  name,
  action,
}: {
  readonly state: DownloadState;
  readonly row: UrlDownloadSchema;
  readonly live: UrlDownloadLive;
  readonly name: string;
  readonly action: ReactNode;
}) {
  const { t, formatBytes, formatNumber } = useI18n();
  const meter = downloadMeter(state, row);
  if (!meter) {
    return action;
  }
  const flags = { canceling: live.canceling, stale: live.stale, stalled: live.stalled };
  const parts = downloadMetaParts(state, row, flags, { formatBytes, formatNumber });
  const valueText = meter.valueTextKey
    ? t(meter.valueTextKey, {
        percent: formatNumber(meter.percent ?? 0),
        done: formatBytes(row.bytes_done),
        total: row.bytes_total !== null ? formatBytes(row.bytes_total) : "",
      })
    : undefined;
  const width = meter.fill !== null && !meter.indeterminate ? { width: `${meter.fill}%` } : undefined;
  if (state === "ingesting" && row.ingest) {
    return (
      <div className="url-download__meter-group">
        <UrlDownloadStages
          ingest={row.ingest}
          bytesDone={row.bytes_done}
          name={name}
          stale={live.stale}
        />
        <div className="url-download__foot">
          <p className="url-download__meta">
            {live.stale ? <span>{t("chat.urlDownload.reconnecting")}</span> : null}
          </p>
          {action}
        </div>
      </div>
    );
  }
  return (
    <div className={meterClass(meter, live, state)}>
      <div className="url-download__meter-head">
        <span className="url-download__stage">{t(meter.stageKey)}</span>
        {meter.showPercent && meter.percent !== null ? (
          <span className="url-download__percent">
            {t("chat.urlDownload.percent", { percent: formatNumber(meter.percent) })}
          </span>
        ) : null}
      </div>
      <div
        className="url-download__track"
        role="progressbar"
        aria-label={t("chat.urlDownload.progressAria", { name })}
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={meter.valueNow ?? undefined}
        aria-valuetext={valueText}
      >
        <span className="url-download__fill" style={width} />
      </div>
      <div className="url-download__foot">
        <p className="url-download__meta">
          {parts.map((part) => (
            <span key={part.key ?? "size"}>{partText(part, t)}</span>
          ))}
        </p>
        {action}
      </div>
    </div>
  );
}

function DownloadDetails({
  meta,
  row,
  state,
  step,
  entryId,
  callId,
  errorCode,
  url,
}: {
  readonly meta: ToolResultMeta;
  readonly row: UrlDownloadSchema | null;
  readonly state: DownloadState;
  readonly step: number | null;
  readonly entryId: number | null;
  readonly callId: string | null;
  readonly errorCode: string | null;
  readonly url: string | null;
}) {
  const { t } = useI18n();
  const toolDetail = state === "refused" ? (meta.detail ?? stringValue(meta.data?.detail)) : null;
  const detail = row?.error_detail ?? toolDetail;
  return (
    <details className="chat-tool-step__details">
      <summary className="chat-tool-step__details-summary">
        <span className="chat-tool-step__details-label">{t("chat.timeline.details")}</span>
      </summary>
      <div className="chat-tool-step__details-body">
        <p className="chat-result__meta chat-tool-step__meta">
          {step !== null ? <span>{t("chat.timeline.step", { step })}</span> : null}
          {entryId !== null ? <span>{t("chat.tool.entry", { id: entryId })}</span> : null}
          {callId ? (
            <span className="chat-tool-step__call" title={callId}>
              {t("chat.timeline.callId", { id: callId })}
            </span>
          ) : null}
          {errorCode ? (
            <span className="chat-result__error-code">
              {t("chat.timeline.errorCode", { code: errorCode })}
            </span>
          ) : null}
        </p>
        {url ? (
          <code className="chat-tool-step__url" title={url}>
            {url}
          </code>
        ) : null}
        {detail ? <ToolErrorDetail detail={detail} /> : null}
        <ToolFullRecord raw={meta.rawResult} data={meta.data} />
      </div>
    </details>
  );
}

function DownloadNote({
  state,
  failedLine,
}: {
  readonly state: DownloadState;
  readonly failedLine: ReturnType<typeof downloadErrorLine> | null;
}) {
  const { t, formatBytes } = useI18n();
  if (state === "awaiting") {
    return (
      <p className="chat-memory-step__note">
        <span className="chat-pulse" aria-hidden="true" />
        {t("chat.urlDownload.awaitingNote")}
      </p>
    );
  }
  if (state === "declined") {
    return (
      <p className="chat-memory-step__note">
        <Icon name="info" size={13} />
        {t("chat.approval.files.declinedNote")}
      </p>
    );
  }
  if (state === "ingesting") {
    return (
      <p className="chat-memory-step__note">
        <Icon name="info" size={13} />
        {t("chat.urlDownload.indexingNote")}
      </p>
    );
  }
  if (state === "canceled") {
    return (
      <p className="chat-memory-step__note">
        <Icon name="info" size={13} />
        {t("chat.urlDownload.canceledNote")}
      </p>
    );
  }
  if (failedLine) {
    const line = t(failedLine.key, {
      limit: failedLine.limit !== null ? formatBytes(failedLine.limit) : "",
    });
    return (
      <p className="chat-memory-step__note is-error">
        <Icon name="info" size={13} />
        {state === "failed" ? `${line} ${t("chat.urlDownload.failedTold")}` : line}
      </p>
    );
  }
  return null;
}
