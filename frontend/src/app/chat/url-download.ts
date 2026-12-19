import { readUrlDownloadRow } from "../../apis/url-download-stream";
import { basename, parentPath } from "../../lib/format";
import { libraryFileUrl, libraryFolderUrl } from "../../lib/library-url";
import type { UrlDownloadSchema } from "../generated-apis-types/schemas";
import type { TranslationKey } from "../i18n";
import type { BadgeTone } from "../type/ui";
import { isDeclined } from "./file-approval";
import type { ToolResultMeta } from "./types";
import { numberValue, stringValue } from "./types";

/**
 * The chat card of one `download_url` call: pure rules from the tool step and
 * the download row (snapshot or SSE frame) to what the card shows. Names, URLs,
 * and paths are user content and are never translated.
 */

export type DownloadStatus = UrlDownloadSchema["status"];

/** Where one download stands, as the card shows it. */
export type DownloadState =
  | "awaiting"
  | "declined"
  | "refused"
  | "queued"
  | "downloading"
  | "ingesting"
  | "ready"
  | "failed"
  | "canceled";

/** A download with no byte or keepalive for this long counts as a lost stream. */
// The server sends a keepalive after 15 s of quiet, so the client waits a
// little longer before it calls the stream lost.
export const STALE_AFTER_MS = 20_000;

/** A running download without a positive speed for this long reads "waiting for data". */
export const STALL_AFTER_MS = 5_000;

const TERMINAL: readonly DownloadStatus[] = ["ready", "failed", "canceled"];

export function isTerminalDownload(status: DownloadStatus): boolean {
  return TERMINAL.includes(status);
}

/** A download that is still running or waiting (the card can cancel it). */
export function isActiveDownload(state: DownloadState): boolean {
  return state === "queued" || state === "downloading" || state === "ingesting";
}

export interface DownloadStep {
  /** The download row id; `null` before the call queued one. */
  readonly downloadId: number | null;
  /** The queued row saved with the tool result (stale once the download runs). */
  readonly snapshot: UrlDownloadSchema | null;
  readonly url: string | null;
  readonly fileName: string | null;
  /** The `path` the tool reported, else the folder the call asked for. */
  readonly path: string | null;
  /** The size limit a refused `url_download_too_large` call names, if any. */
  readonly maxBytes: number | null;
}

/** The download of one tool step, from its result data or (before one) its arguments. */
export function readDownloadStep(meta: Pick<ToolResultMeta, "arguments" | "data">): DownloadStep {
  const data = meta.data;
  const args = meta.arguments;
  const snapshot = readUrlDownloadRow(data?.download);
  return {
    downloadId: numberValue(data?.download_id) ?? snapshot?.id ?? null,
    snapshot,
    url: snapshot?.url || stringValue(data?.url) || stringValue(args?.url),
    fileName: stringValue(args?.file_name),
    path: snapshot?.target_path || stringValue(data?.path) || null,
    maxBytes: numberValue(data?.max_bytes),
  };
}

/** The last non-empty path segment of a URL, decoded when possible. */
function urlFileName(url: string | null): string | null {
  if (!url) {
    return null;
  }
  try {
    const last = new URL(url).pathname.split("/").filter(Boolean).pop();
    if (!last) {
      return null;
    }
    try {
      return decodeURIComponent(last);
    } catch {
      return last;
    }
  } catch {
    return null;
  }
}

/**
 * The file name the card shows: the row's, the requested one, the reported
 * path's, then the URL's last segment. `null` means "Untitled download".
 */
export function downloadName(row: UrlDownloadSchema | null, step: DownloadStep): string | null {
  return (
    stringValue(row?.file_name) ??
    step.fileName ??
    (step.path ? stringValue(basename(step.path)) : null) ??
    urlFileName(row?.url ?? step.url)
  );
}

/** A URL's host as the URL parser gives it (punycode stays punycode). */
export function hostOf(url: string | null): string | null {
  if (!url) {
    return null;
  }
  try {
    return new URL(url).hostname || null;
  } catch {
    return null;
  }
}

/** A URL safe to link: only `http:` and `https:`. */
export function httpHref(url: string | null): string | null {
  if (!url) {
    return null;
  }
  try {
    const parsed = new URL(url);
    return parsed.protocol === "http:" || parsed.protocol === "https:" ? url : null;
  } catch {
    return null;
  }
}

/** The redirect target's host, when it differs from the requested one. */
export function redirectedHost(row: UrlDownloadSchema | null): string | null {
  if (!row?.final_url) {
    return null;
  }
  const from = hostOf(row.url);
  const to = hostOf(row.final_url);
  return to && to !== from ? to : null;
}

/** Where "Open in File library" goes: the file, else its folder. */
export function downloadLibraryHref(row: UrlDownloadSchema | null, step: DownloadStep): string | null {
  if (row?.file_id) {
    return libraryFileUrl(row.file_id);
  }
  const path = row?.target_path || step.path;
  return path ? libraryFolderUrl(parentPath(path)) : null;
}

/** The card state from the newest row, else from the tool step itself. */
export function downloadState(
  meta: Pick<ToolResultMeta, "status" | "errorCode">,
  row: UrlDownloadSchema | null,
): DownloadState {
  if (row) {
    return row.status === "ingesting" ? "ingesting" : row.status;
  }
  if (isDeclined(meta.errorCode)) {
    return "declined";
  }
  const status = meta.status?.toLowerCase() ?? "";
  if (status === "pending") {
    return "awaiting";
  }
  if (status === "" || status === "running" || status === "ok" || status === "success" || status === "completed") {
    return "queued";
  }
  return "refused";
}

/** Whole percent, floored so 100 % appears only when every byte is in. */
export function downloadPercent(row: UrlDownloadSchema): number | null {
  const total = row.bytes_total;
  if (total === null || total <= 0 || row.bytes_done > total) {
    return null;
  }
  const raw = row.progress_pct ?? (row.bytes_done / total) * 100;
  return Math.max(0, Math.min(100, Math.floor(raw)));
}

/** The badge word and tone of each state. */
export function downloadBadge(state: DownloadState): { readonly key: TranslationKey; readonly tone: BadgeTone } {
  switch (state) {
    case "awaiting":
      return { key: "chat.urlDownload.badgeAwaiting", tone: "ochre" };
    case "declined":
      return { key: "chat.approval.files.declined", tone: "neutral" };
    case "refused":
      return { key: "chat.urlDownload.badgeNotStarted", tone: "vermilion" };
    case "queued":
      return { key: "chat.urlDownload.badgeQueued", tone: "neutral" };
    case "downloading":
      return { key: "chat.urlDownload.badgeDownloading", tone: "ochre" };
    case "ingesting":
      return { key: "chat.urlDownload.badgeIndexing", tone: "ochre" };
    case "ready":
      return { key: "chat.urlDownload.badgeReady", tone: "moss" };
    case "failed":
      return { key: "chat.urlDownload.badgeFailed", tone: "vermilion" };
    default:
      return { key: "chat.urlDownload.badgeCanceled", tone: "neutral" };
  }
}

const STAGE_KEYS: Readonly<Partial<Record<DownloadState, TranslationKey>>> = {
  queued: "chat.urlDownload.stage.queued",
  downloading: "chat.urlDownload.stage.downloading",
  ingesting: "chat.urlDownload.stage.indexing",
  ready: "chat.urlDownload.stage.saved",
  failed: "chat.urlDownload.stage.failed",
  canceled: "chat.urlDownload.stage.canceled",
};

/** What the meter draws. `fill` is a width percent, `null` for no inline width. */
export interface DownloadMeter {
  readonly stageKey: TranslationKey;
  readonly determinate: boolean;
  readonly indeterminate: boolean;
  readonly indexing: boolean;
  readonly percent: number | null;
  readonly showPercent: boolean;
  readonly fill: number | null;
  /** `aria-valuenow`; `null` omits it (an indeterminate bar). */
  readonly valueNow: number | null;
  readonly valueTextKey: TranslationKey | null;
}

export interface DownloadFlags {
  /** Cancel was pressed (or the server already has the request). */
  readonly canceling: boolean;
  /** The live stream is lost and polling stands in for it. */
  readonly stale: boolean;
  /** Running without a positive speed for `STALL_AFTER_MS`. */
  readonly stalled: boolean;
}

/** The meter for a state, or `null` when the card shows none. */
export function downloadMeter(state: DownloadState, row: UrlDownloadSchema | null): DownloadMeter | null {
  const stageKey = STAGE_KEYS[state];
  if (!stageKey || !row) {
    return null;
  }
  const percent = downloadPercent(row);
  const base = {
    stageKey,
    determinate: false,
    indeterminate: false,
    indexing: false,
    percent,
    showPercent: false,
    fill: null,
    valueNow: null,
    valueTextKey: null,
  } satisfies DownloadMeter;
  switch (state) {
    case "queued":
      return { ...base, fill: 0, valueTextKey: "chat.urlDownload.valueQueued" };
    case "downloading":
      return percent === null
        ? { ...base, indeterminate: true, valueTextKey: "chat.urlDownload.valueSoFar" }
        : {
            ...base,
            determinate: true,
            showPercent: true,
            fill: percent,
            valueNow: percent,
            valueTextKey: "chat.urlDownload.valueDeterminate",
          };
    case "ingesting":
      return {
        ...base,
        indeterminate: true,
        indexing: true,
        valueTextKey: "chat.urlDownload.valueIndexing",
      };
    case "ready":
      return { ...base, fill: 100, valueNow: 100 };
    default:
      // failed / canceled: frozen where it stopped; nothing to show before a byte.
      if (row.bytes_done <= 0) {
        return null;
      }
      return { ...base, fill: percent ?? 100, valueNow: percent };
  }
}

/** One translated meta part: a key and its variables, formatted by the card. */
export interface MetaPart {
  readonly key: TranslationKey | null;
  /** Raw text when `key` is null (a plain size). */
  readonly text?: string;
  readonly vars?: Readonly<Record<string, string>>;
}

export interface MetaFormatters {
  readonly formatBytes: (value: number) => string;
  readonly formatNumber: (value: number) => string;
}

/** A remaining time in the units the card uses, or `null` when not worth showing. */
export function etaPart(remainingSeconds: number, formatNumber: (value: number) => string): MetaPart | null {
  if (!Number.isFinite(remainingSeconds) || remainingSeconds < 1) {
    return null;
  }
  return durationPart(remainingSeconds, formatNumber, true);
}

/**
 * Seconds, minutes, or hours and minutes, always rounded up. A remaining time
 * of 10 s or more steps by 5 s so the line does not flicker every tick.
 */
export function durationPart(
  seconds: number,
  formatNumber: (value: number) => string,
  remaining: boolean,
): MetaPart {
  let whole = Math.max(1, Math.ceil(seconds));
  if (remaining && whole >= 10 && whole < 60) {
    whole = Math.ceil(whole / 5) * 5;
  }
  if (whole < 60) {
    return {
      key: remaining ? "chat.urlDownload.etaSeconds" : "chat.urlDownload.tookSeconds",
      vars: { count: formatNumber(whole) },
    };
  }
  const minutes = Math.ceil(whole / 60);
  if (minutes < 60) {
    return {
      key: remaining ? "chat.urlDownload.etaMinutes" : "chat.urlDownload.tookMinutes",
      vars: { count: formatNumber(minutes) },
    };
  }
  let hours = Math.floor(whole / 3600);
  let rest = Math.ceil((whole - hours * 3600) / 60);
  if (rest >= 60) {
    hours += 1;
    rest = 0;
  }
  return {
    key: remaining ? "chat.urlDownload.etaHours" : "chat.urlDownload.tookHours",
    vars: { hours: formatNumber(hours), minutes: formatNumber(rest) },
  };
}

function elapsedSeconds(row: UrlDownloadSchema): number | null {
  if (!row.started_at || !row.finished_at) {
    return null;
  }
  const started = Date.parse(row.started_at);
  const finished = Date.parse(row.finished_at);
  return Number.isNaN(started) || Number.isNaN(finished) || finished < started
    ? null
    : (finished - started) / 1000;
}

/** "12 MB of 48 MB" when the size is known, else "12 MB so far" (or a plain size when settled). */
function bytesPart(row: UrlDownloadSchema, fmt: MetaFormatters, settled: boolean): MetaPart {
  const done = fmt.formatBytes(row.bytes_done);
  if (downloadPercent(row) !== null && row.bytes_total !== null) {
    return {
      key: "chat.urlDownload.metaOfTotal",
      vars: { done, total: fmt.formatBytes(row.bytes_total) },
    };
  }
  return settled ? { key: null, text: done } : { key: "chat.urlDownload.metaSoFar", vars: { done } };
}

/** The meta line of a running download: bytes, then speed and time left, or why it waits. */
function downloadingParts(row: UrlDownloadSchema, flags: DownloadFlags, fmt: MetaFormatters): MetaPart[] {
  const bytes = bytesPart(row, fmt, false);
  if (flags.stale) {
    return [bytes, { key: "chat.urlDownload.reconnecting" }];
  }
  if (flags.canceling) {
    return [bytes];
  }
  if (flags.stalled) {
    return [bytes, { key: "chat.urlDownload.stalled" }];
  }
  const speed = row.bytes_per_second;
  if (speed === null || speed <= 0) {
    return [bytes];
  }
  const parts: MetaPart[] = [
    bytes,
    { key: "chat.urlDownload.speed", vars: { size: fmt.formatBytes(speed) } },
  ];
  if (row.bytes_total !== null && downloadPercent(row) !== null) {
    const eta = etaPart((row.bytes_total - row.bytes_done) / speed, fmt.formatNumber);
    if (eta) {
      parts.push(eta);
    }
  }
  return parts;
}

/** The meta line beside the meter, as parts the card joins with a CSS `·`. */
export function downloadMetaParts(
  state: DownloadState,
  row: UrlDownloadSchema | null,
  flags: DownloadFlags,
  fmt: MetaFormatters,
): MetaPart[] {
  if (!row) {
    return [];
  }
  switch (state) {
    case "queued":
      if (flags.stale) {
        return [{ key: "chat.urlDownload.reconnecting" }];
      }
      return [{ key: "chat.urlDownload.queuedMeta" }];
    case "downloading":
      return downloadingParts(row, flags, fmt);
    case "ingesting": {
      const saved: MetaPart = {
        key: "chat.urlDownload.metaSaved",
        vars: { size: fmt.formatBytes(row.bytes_done) },
      };
      return flags.stale ? [saved, { key: "chat.urlDownload.reconnecting" }] : [saved];
    }
    case "ready": {
      const parts: MetaPart[] = [{ key: null, text: fmt.formatBytes(row.bytes_done) }];
      const elapsed = elapsedSeconds(row);
      if (elapsed !== null) {
        parts.push(durationPart(elapsed, fmt.formatNumber, false));
      }
      return parts;
    }
    case "failed":
    case "canceled":
      return row.bytes_done > 0 ? [bytesPart(row, fmt, true)] : [];
    default:
      return [];
  }
}

const ERROR_LINES: Readonly<Record<string, TranslationKey>> = {
  url_download_invalid_url: "chat.urlDownload.error.invalidUrl",
  url_download_blocked_address: "chat.urlDownload.error.blockedAddress",
  url_download_http_error: "chat.urlDownload.error.httpError",
  url_download_timeout: "chat.urlDownload.error.timeout",
};

/** The one line that explains a refusal or failure. */
export function downloadErrorLine(
  errorCode: string | null,
  maxBytes: number | null,
): { readonly key: TranslationKey; readonly limit: number | null } {
  if (errorCode === "url_download_too_large") {
    return maxBytes !== null && maxBytes > 0
      ? { key: "chat.urlDownload.error.tooLarge", limit: maxBytes }
      : { key: "chat.urlDownload.error.tooLargePlain", limit: null };
  }
  return { key: (errorCode ? ERROR_LINES[errorCode] : undefined) ?? "chat.urlDownload.error.failed", limit: null };
}

/**
 * Prefer the newer row. Equal times are accepted (the stream's first
 * snapshot replaces the seed), older ones are dropped (a late poll).
 */
export function newerDownloadRow(
  current: UrlDownloadSchema | null,
  incoming: UrlDownloadSchema,
): UrlDownloadSchema {
  if (!current || current.id !== incoming.id) {
    return incoming;
  }
  const before = Date.parse(current.updated_at);
  const after = Date.parse(incoming.updated_at);
  if (Number.isNaN(before) || Number.isNaN(after)) {
    return incoming;
  }
  return after >= before ? incoming : current;
}

/** True when a new attempt restarted the count, so the fill must jump back. */
export function isAttemptRestart(previous: UrlDownloadSchema | null, next: UrlDownloadSchema): boolean {
  return previous !== null && previous.id === next.id && next.bytes_done < previous.bytes_done;
}

/** Since when a running download has shown no speed; `null` while it moves. */
export function nextStallSince(
  since: number | null,
  row: UrlDownloadSchema,
  now: number,
): number | null {
  if (row.status !== "downloading") {
    return null;
  }
  const speed = row.bytes_per_second;
  if (speed !== null && speed > 0) {
    return null;
  }
  return since ?? now;
}

export function isStalled(since: number | null, now: number): boolean {
  return since !== null && now - since >= STALL_AFTER_MS;
}

const ANNOUNCE_KEYS: Readonly<Partial<Record<DownloadStatus, TranslationKey>>> = {
  downloading: "chat.urlDownload.announce.started",
  ingesting: "chat.urlDownload.announce.indexing",
  ready: "chat.urlDownload.announce.ready",
  failed: "chat.urlDownload.announce.failed",
  canceled: "chat.urlDownload.announce.canceled",
};

/** The screen-reader line for a status change seen live; none on the first row. */
export function downloadAnnouncement(
  previous: DownloadStatus | null,
  next: DownloadStatus,
): TranslationKey | null {
  if (previous === null || previous === next) {
    return null;
  }
  return ANNOUNCE_KEYS[next] ?? null;
}

/** Wait before the next stream attempt: 1 s, 2 s, 4 s, … up to 15 s. */
export function reconnectDelay(attempt: number): number {
  return Math.min(15_000, 1_000 * 2 ** Math.max(0, attempt));
}
