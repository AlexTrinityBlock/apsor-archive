/**
 * Composer-side helpers for chat uploads.
 *
 * A file sent with a message is an ordinary archive file: the composer
 * uploads it into the account's chat-upload folder at once and keeps only its
 * reserved file id and display metadata for the message.
 */
import { ApiError } from "../../apis/fetch-client";
import { isAcceptedFileName } from "../../lib/archive-file-types";
import { getUploadChatFileUrl } from "../generated-apis-types/files/files";
import type { ChatUploadSchema, IngestJobSchema } from "../generated-apis-types/schemas";
import { getActiveLocale, translate } from "../i18n";
import type { ChatFileView } from "./types";

/** Matches the server's per-message limit (`MAX_CHAT_FILES_PER_MESSAGE`). */
export const MAX_CHAT_FILES_PER_MESSAGE = 8;

const CHAT_IMAGE_TYPES = ["image/png", "image/jpeg", "image/webp"] as const;

/**
 * `uploading` sends the bytes, `processing` waits for the durable ingest job
 * to index the file, `ready` means it is indexed, and `error` is an upload or
 * ingest failure the person removes.
 */
export type ComposerAttachmentStatus =
  | "uploading"
  | "processing"
  | "ready"
  | "error";

export interface ComposerAttachment {
  readonly key: string;
  readonly status: ComposerAttachmentStatus;
  readonly fileName: string;
  readonly mimeType: string;
  /** The local file's size, shown on the chip once it is ready. */
  readonly sizeBytes: number;
  readonly progress: number;
  /** Ingest progress in whole percent while `processing`; null if unknown. */
  readonly ingestPct: number | null;
  /** A local object URL for an image, revoked when the chip goes away. */
  readonly previewUrl: string | null;
  readonly file: ChatFileView | null;
  readonly error: string | null;
}

export interface ChatFileUploadOptions {
  readonly file: File;
  readonly signal?: AbortSignal;
  readonly onProgress?: (percent: number) => void;
}

interface ErrorRecord {
  [key: string]: unknown;
}

function isRecord(value: unknown): value is ErrorRecord {
  return typeof value === "object" && value !== null;
}

function clampPercent(value: number): number {
  return Math.max(0, Math.min(100, Math.round(value)));
}

function xhrPayload(xhr: XMLHttpRequest): unknown {
  const text = xhr.responseText;
  if (!text) {
    return null;
  }
  try {
    return JSON.parse(text) as unknown;
  } catch {
    return text;
  }
}

function payloadText(payload: unknown, key: string): string | null {
  if (!isRecord(payload)) {
    return null;
  }
  const value = payload[key];
  return typeof value === "string" && value.trim().length > 0 ? value : null;
}

function xhrFailure(xhr: XMLHttpRequest): ApiError {
  const payload = xhrPayload(xhr);
  const code = payloadText(payload, "error") ?? "http_error";
  const status = xhr.status;
  // Match the shared fetch mutator so an expired session still leaves the
  // signed-in shell even when the request was an XHR upload.
  if (
    typeof window !== "undefined" &&
    (code === "account_disabled" ||
      (status === 401 &&
        (code === "authentication_required" || code === "unauthorized")))
  ) {
    window.dispatchEvent(new Event("apsor-archive:unauthorized"));
  }
  return new ApiError(
    status,
    code,
    payloadText(payload, "detail") ??
      translate(getActiveLocale(), "core.errors.generic"),
    payload,
  );
}

/**
 * Upload one chat file through XHR so the composer can show real byte
 * progress and abort the request before the server finishes storing it.
 *
 * This is the deliberate upload exception to the generated `apiFetch` client:
 * fetch has no portable upload-progress event. The URL, response shape, and
 * `ApiError` contract still come from the generated API surface.
 *
 * @param options - Upload inputs.
 * @param options.file - The file selected, dropped, or pasted by the user.
 * @param options.signal - Optional signal whose abort calls `xhr.abort()`.
 * @param options.onProgress - Optional integer-percent progress callback.
 * @returns The queued upload, with its reserved file id, after `202`.
 * @throws {ApiError} When the server rejects the upload.
 * @throws {DOMException} With name `AbortError` when the signal aborts it.
 */
export function uploadChatFile({
  file,
  signal,
  onProgress,
}: ChatFileUploadOptions): Promise<ChatUploadSchema> {
  return new Promise((resolve, reject) => {
    if (signal?.aborted) {
      reject(new DOMException("The upload was aborted.", "AbortError"));
      return;
    }
    const xhr = new XMLHttpRequest();
    let lastPercent = -1;
    let settled = false;

    const abort = () => {
      if (settled) {
        return;
      }
      xhr.abort();
    };
    const finish = () => {
      signal?.removeEventListener("abort", abort);
    };
    const fail = (error: unknown) => {
      if (settled) {
        return;
      }
      settled = true;
      finish();
      reject(error);
    };

    xhr.open("POST", getUploadChatFileUrl());
    xhr.upload.onprogress = (event) => {
      if (!event.lengthComputable || event.total <= 0) {
        return;
      }
      const percent = clampPercent((event.loaded / event.total) * 100);
      if (percent === lastPercent) {
        return;
      }
      lastPercent = percent;
      onProgress?.(percent);
    };
    xhr.onload = () => {
      if (settled) {
        return;
      }
      if (xhr.status >= 200 && xhr.status < 300) {
        const payload = xhrPayload(xhr);
        if (isRecord(payload) && typeof payload.file_id === "number") {
          settled = true;
          finish();
          resolve(payload as unknown as ChatUploadSchema);
          return;
        }
        fail(
          new ApiError(
            0,
            "invalid_response",
            translate(getActiveLocale(), "core.errors.generic"),
            payload,
          ),
        );
        return;
      }
      fail(xhrFailure(xhr));
    };
    xhr.onerror = () => {
      fail(
        new ApiError(
          0,
          "network_error",
          translate(getActiveLocale(), "core.errors.network_error"),
          null,
        ),
      );
    };
    xhr.onabort = () => {
      fail(new DOMException("The upload was aborted.", "AbortError"));
    };
    xhr.ontimeout = () => {
      fail(
        new ApiError(
          0,
          "network_error",
          translate(getActiveLocale(), "core.errors.network_error"),
          null,
        ),
      );
    };
    signal?.addEventListener("abort", abort, { once: true });

    const form = new FormData();
    form.append("file", file);
    xhr.send(form);
  });
}

/** True when an upload rejection came from the composer aborting it. */
export function isUploadAbortError(error: unknown): boolean {
  return error instanceof DOMException && error.name === "AbortError";
}

/** Whole-percent ingest progress of a job, clamped; null when unreported. */
export function ingestPercent(
  job: Pick<IngestJobSchema, "progress_pct" | "status">,
): number | null {
  if (job.status === "queued" || !Number.isFinite(job.progress_pct)) {
    return null;
  }
  return clampPercent(job.progress_pct);
}

/** True while any chip is still uploading or being processed. */
export function attachmentsWaiting(
  attachments: readonly Pick<ComposerAttachment, "status">[],
): boolean {
  return attachments.some(
    (item) => item.status === "uploading" || item.status === "processing",
  );
}

/** True when every chip is indexed (an empty list counts as ready). */
export function attachmentsAllReady(
  attachments: readonly Pick<ComposerAttachment, "status">[],
): boolean {
  return attachments.every((item) => item.status === "ready");
}

/** The message-side view of a finished upload. */
export function chatFileView(uploaded: ChatUploadSchema): ChatFileView {
  return {
    fileId: uploaded.file_id,
    fileName: uploaded.file_name,
    mimeType: uploaded.mime_type,
    sizeBytes: uploaded.size_bytes,
    width: null,
    height: null,
  };
}

function baseMime(file: File): string {
  return file.type.split(";", 1)[0]?.trim().toLowerCase() ?? "";
}

/** Whether the composer can show a local preview of a file. */
export function isChatImageFile(file: File): boolean {
  return (CHAT_IMAGE_TYPES as readonly string[]).includes(baseMime(file));
}

/** Whether the archive accepts the file by name (the server still decides). */
export function isChatUploadFile(file: File): boolean {
  return isAcceptedFileName(file.name);
}

/** A pasted screenshot has no name; give it one with the right suffix. */
export function nameClipboardImage(file: File, index: number): File {
  if ((file.name ?? "").trim().length > 0 || !isChatImageFile(file)) {
    return file;
  }
  const mime = baseMime(file);
  let suffix = ".png";
  if (mime === "image/jpeg") {
    suffix = ".jpg";
  } else if (mime === "image/webp") {
    suffix = ".webp";
  }
  return new File([file], `pasted-image-${Date.now()}-${index + 1}${suffix}`, {
    type: file.type || "image/png",
    lastModified: file.lastModified,
  });
}

/** Collect every file in a clipboard payload; unnamed images get a name. */
export function clipboardFiles(data: DataTransfer | null): File[] {
  if (!data) {
    return [];
  }
  const candidates = Array.from(data.files ?? []);
  if (candidates.length === 0) {
    for (const item of Array.from(data.items ?? [])) {
      if (item.kind !== "file") {
        continue;
      }
      const file = item.getAsFile();
      if (file) {
        candidates.push(file);
      }
    }
  }
  return candidates.map(nameClipboardImage);
}

export function formatAttachmentBytes(value: number): string {
  if (value < 1024) {
    return `${value} B`;
  }
  if (value < 1024 * 1024) {
    return `${Math.round(value / 1024)} KB`;
  }
  return `${(value / (1024 * 1024)).toFixed(1)} MB`;
}

/** The short type label of a chip: the file's extension in capitals. */
export function fileTypeLabel(fileName: string): string {
  const dot = fileName.lastIndexOf(".");
  return dot > 0 && dot < fileName.length - 1
    ? fileName.slice(dot + 1).toUpperCase()
    : "FILE";
}
