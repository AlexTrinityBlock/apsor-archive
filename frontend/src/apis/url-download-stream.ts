/**
 * Streaming transport for one URL download's progress.
 *
 * The generated client describes `GET /url-downloads/{id}/events` as a plain
 * query, so the chat's download card uses this small fetch client instead (the
 * URL still comes from the generated helper). Every `snapshot` and `progress`
 * frame carries the whole download row; `: keepalive` comments are reported
 * so the card can tell a quiet stream from a lost one. The stream ends after a
 * terminal status; the durable row stays authoritative and the caller polls
 * `getUrlDownload` when the stream fails.
 */
import { ApiError } from "./fetch-client";
import { readSseStream, type SseFrame } from "./sse";
import { isAbortError, networkError, readStreamFailure } from "./stream-http";
import { getActiveLocale, translate } from "../app/i18n/translate";
import { getStreamUrlDownloadEventsUrl } from "../app/generated-apis-types/url-downloads/url-downloads";
import type { UrlDownloadSchema } from "../app/generated-apis-types/schemas";

export const URL_DOWNLOAD_EVENT_TYPES = ["snapshot", "progress"] as const;

const URL_DOWNLOAD_STATUSES: readonly UrlDownloadSchema["status"][] = [
  "queued",
  "downloading",
  "ingesting",
  "ready",
  "failed",
  "canceled",
];

type UnknownRecord = Record<string, unknown>;

function isRecord(value: unknown): value is UnknownRecord {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function text(value: unknown): string | null {
  return typeof value === "string" ? value : null;
}

function count(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

function isDownloadStatus(value: unknown): value is UrlDownloadSchema["status"] {
  return (
    typeof value === "string" &&
    (URL_DOWNLOAD_STATUSES as readonly string[]).includes(value)
  );
}

const INGEST_STAGES: readonly string[] = [
  "queued",
  "chunking",
  "contextualizing",
  "embedding",
  "finishing",
  "done",
  "failed",
];

/** The linked ingest job's progress, or `null` when absent or malformed. */
function readIngest(value: unknown): UrlDownloadSchema["ingest"] {
  if (!isRecord(value) || typeof value.stage !== "string" || !INGEST_STAGES.includes(value.stage)) {
    return null;
  }
  return {
    stage: value.stage as NonNullable<UrlDownloadSchema["ingest"]>["stage"],
    chunks_total: count(value.chunks_total),
    contextualized: count(value.contextualized),
    embedded: count(value.embedded),
    context_skipped: value.context_skipped === true,
  };
}

/**
 * Read one download row from untrusted JSON (an SSE frame or the queued
 * snapshot saved with the tool result). Returns `null` when the identity,
 * status, byte count, or update time is missing.
 */
export function readUrlDownloadRow(value: unknown): UrlDownloadSchema | null {
  if (!isRecord(value)) {
    return null;
  }
  const id = count(value.id);
  const bytesDone = count(value.bytes_done);
  const updatedAt = text(value.updated_at);
  if (id === null || !isDownloadStatus(value.status) || bytesDone === null || !updatedAt) {
    return null;
  }
  const url = text(value.url) ?? "";
  return {
    id,
    status: value.status,
    url,
    final_url: text(value.final_url),
    host: text(value.host) ?? "",
    conversation_id: count(value.conversation_id),
    folder_path: text(value.folder_path) ?? "",
    file_name: text(value.file_name) ?? "",
    target_path: text(value.target_path) ?? "",
    bytes_done: bytesDone,
    bytes_total: count(value.bytes_total),
    progress_pct: count(value.progress_pct),
    bytes_per_second: count(value.bytes_per_second),
    mime_type: text(value.mime_type),
    file_id: count(value.file_id),
    ingest_job_id: count(value.ingest_job_id),
    ingest: readIngest(value.ingest),
    error_code: text(value.error_code),
    error_detail: text(value.error_detail),
    cancel_requested: value.cancel_requested === true,
    attempts: count(value.attempts) ?? 0,
    created_at: text(value.created_at) ?? updatedAt,
    updated_at: updatedAt,
    started_at: text(value.started_at),
    finished_at: text(value.finished_at),
  };
}

/** Normalize one SSE frame, ignoring unknown event names and malformed data. */
export function parseUrlDownloadFrame(frame: SseFrame): UrlDownloadSchema | null {
  if (!(URL_DOWNLOAD_EVENT_TYPES as readonly string[]).includes(frame.event)) {
    return null;
  }
  try {
    return readUrlDownloadRow(JSON.parse(frame.data) as unknown);
  } catch {
    return null;
  }
}

export interface StreamUrlDownloadOptions {
  readonly downloadId: number;
  readonly signal?: AbortSignal;
  /** Each row the stream sends, in order. */
  readonly onRow: (row: UrlDownloadSchema) => void;
  /** Any sign of life: a row or a keepalive comment. */
  readonly onActivity?: () => void;
}

/**
 * Open one download's SSE stream with cookie authentication.
 *
 * Resolves when the server closes the stream (after a terminal status, or on
 * a server restart). Aborting `signal` rejects with the abort error; the
 * download itself is not canceled.
 */
export async function streamUrlDownload({
  downloadId,
  signal,
  onRow,
  onActivity,
}: StreamUrlDownloadOptions): Promise<void> {
  let response: Response;
  try {
    response = await fetch(getStreamUrlDownloadEventsUrl(downloadId), {
      method: "GET",
      credentials: "same-origin",
      headers: { Accept: "text/event-stream" },
      signal,
    });
  } catch (error) {
    if (isAbortError(error)) {
      throw error;
    }
    throw networkError();
  }
  if (!response.ok) {
    throw await readStreamFailure(response);
  }
  if (!response.body) {
    throw new ApiError(
      502,
      "stream_unavailable",
      translate(getActiveLocale(), "core.errors.generic"),
      null,
    );
  }
  await readSseStream(
    response.body,
    (frame) => {
      onActivity?.();
      const row = parseUrlDownloadFrame(frame);
      if (row) {
        onRow(row);
      }
    },
    { onComment: () => onActivity?.() },
  );
}
