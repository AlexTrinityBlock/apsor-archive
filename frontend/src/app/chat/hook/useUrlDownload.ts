import { useCallback, useEffect, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";

import { ApiError } from "../../../apis/fetch-client";
import { streamUrlDownload } from "../../../apis/url-download-stream";
import { invalidateArchiveViews } from "../../../lib/archive-query-keys";
import { useToast } from "../../component/Toast";
import {
  cancelUrlDownload,
  getGetUrlDownloadQueryKey,
  getUrlDownload,
} from "../../generated-apis-types/url-downloads/url-downloads";
import type { UrlDownloadSchema } from "../../generated-apis-types/schemas";
import { useApiErrorMessage, type TranslationKey } from "../../i18n";
import {
  downloadAnnouncement,
  isAttemptRestart,
  isStalled,
  isTerminalDownload,
  newerDownloadRow,
  nextStallSince,
  reconnectDelay,
  STALE_AFTER_MS,
  type DownloadStatus,
} from "../url-download";

export interface UrlDownloadLive {
  /** The newest row read from the server; `null` before the first one. */
  readonly row: UrlDownloadSchema | null;
  /** The stream is lost; polling stands in until it reconnects. */
  readonly stale: boolean;
  /** Running without a positive speed for a while. */
  readonly stalled: boolean;
  /** One frame after an attempt restarted, so the fill jumps back without gliding. */
  readonly resetting: boolean;
  /** The last status change seen live, for the polite live region. */
  readonly announcement: TranslationKey | null;
  /** Cancel was pressed or requested, and the row is not terminal yet. */
  readonly canceling: boolean;
  readonly cancel: () => void;
}

/** Statuses after which a retry cannot help: the row is gone or not ours. */
const FINAL_HTTP = new Set([401, 403, 404]);

function wait(ms: number, signal: AbortSignal): Promise<void> {
  return new Promise((resolve) => {
    const timer = window.setTimeout(done, ms);
    function done() {
      window.clearTimeout(timer);
      signal.removeEventListener("abort", done);
      resolve();
    }
    signal.addEventListener("abort", done);
  });
}

function isFinalError(error: unknown): boolean {
  return error instanceof ApiError && FINAL_HTTP.has(error.status);
}

/**
 * Follow one URL download: its SSE stream, a poll and reconnect with backoff
 * when the stream fails or goes quiet, and Cancel. A download already settled
 * in the query cache opens no stream; a reloaded conversation opens one per
 * card, and the server closes it at once for a finished download.
 */
export function useUrlDownload(downloadId: number | null): UrlDownloadLive {
  const queryClient = useQueryClient();
  const toast = useToast();
  const errorMessage = useApiErrorMessage();
  const [row, setRow] = useState<UrlDownloadSchema | null>(() =>
    downloadId === null
      ? null
      : (queryClient.getQueryData<UrlDownloadSchema>(getGetUrlDownloadQueryKey(downloadId)) ?? null),
  );
  const [stale, setStale] = useState(false);
  const [resetting, setResetting] = useState(false);
  const [announcement, setAnnouncement] = useState<TranslationKey | null>(null);
  const [cancelPressed, setCancelPressed] = useState(false);
  const [stallSince, setStallSince] = useState<number | null>(null);
  const [now, setNow] = useState(() => Date.now());

  useEffect(() => {
    if (downloadId === null) {
      return undefined;
    }
    const key = getGetUrlDownloadQueryKey(downloadId);
    const cached = queryClient.getQueryData<UrlDownloadSchema>(key) ?? null;
    if (cached && isTerminalDownload(cached.status)) {
      return undefined;
    }
    const outer = new AbortController();
    let current: UrlDownloadSchema | null = cached;
    let baseline: DownloadStatus | null = null;
    let lastActivity = Date.now();
    let attemptController: AbortController | null = null;

    const apply = (incoming: UrlDownloadSchema) => {
      if (outer.signal.aborted || newerDownloadRow(current, incoming) !== incoming) {
        return;
      }
      const restart = isAttemptRestart(current, incoming);
      current = incoming;
      queryClient.setQueryData(key, incoming);
      setRow(incoming);
      setStallSince((since) => nextStallSince(since, incoming, Date.now()));
      if (restart) {
        setResetting(true);
        window.requestAnimationFrame(() => setResetting(false));
      }
      const said = downloadAnnouncement(baseline, incoming.status);
      if (said) {
        setAnnouncement(said);
      }
      // The file is in the Library once its bytes are saved, and searchable
      // once indexed: refresh the Library views at each step seen live.
      if (
        baseline !== null &&
        baseline !== incoming.status &&
        (incoming.status === "ingesting" || incoming.status === "ready")
      ) {
        invalidateArchiveViews(queryClient);
      }
      baseline = incoming.status;
    };

    const settled = () => current !== null && isTerminalDownload(current.status);

    const timer = window.setInterval(() => {
      const tick = Date.now();
      setNow(tick);
      // No row and no keepalive for too long: drop this attempt and reconnect.
      if (attemptController && tick - lastActivity > STALE_AFTER_MS) {
        setStale(true);
        attemptController.abort();
      }
    }, 1_000);

    const run = async () => {
      let attempt = 0;
      while (!outer.signal.aborted) {
        const controller = new AbortController();
        attemptController = controller;
        const abortAttempt = () => controller.abort();
        outer.signal.addEventListener("abort", abortAttempt);
        lastActivity = Date.now();
        let failed = false;
        try {
          await streamUrlDownload({
            downloadId,
            signal: controller.signal,
            onRow: (incoming) => {
              apply(incoming);
              attempt = 0;
              setStale(false);
            },
            onActivity: () => {
              lastActivity = Date.now();
            },
          });
        } catch (error) {
          if (outer.signal.aborted || isFinalError(error)) {
            return;
          }
          failed = true;
        } finally {
          outer.signal.removeEventListener("abort", abortAttempt);
          attemptController = null;
        }
        if (settled()) {
          return;
        }
        if (failed) {
          setStale(true);
        }
        await wait(reconnectDelay(attempt), outer.signal);
        attempt += 1;
        if (outer.signal.aborted) {
          return;
        }
        // One poll per attempt keeps the card moving while the stream is down.
        try {
          apply(await getUrlDownload(downloadId, { signal: outer.signal }));
        } catch (error) {
          if (outer.signal.aborted || isFinalError(error)) {
            return;
          }
        }
        if (settled()) {
          setStale(false);
          return;
        }
      }
    };
    void run().finally(() => window.clearInterval(timer));

    return () => {
      outer.abort();
      window.clearInterval(timer);
    };
  }, [downloadId, queryClient]);

  const cancel = useCallback(() => {
    if (downloadId === null) {
      return;
    }
    setCancelPressed(true);
    cancelUrlDownload(downloadId)
      .then((updated) => {
        queryClient.setQueryData(getGetUrlDownloadQueryKey(downloadId), updated);
        setRow((previous) => newerDownloadRow(previous, updated));
      })
      .catch((error: unknown) => {
        setCancelPressed(false);
        toast.error(errorMessage(error));
      });
  }, [downloadId, errorMessage, queryClient, toast]);

  const terminal = row !== null && isTerminalDownload(row.status);
  return {
    row,
    stale: stale && !terminal,
    stalled: !terminal && isStalled(stallSince, now),
    resetting,
    announcement,
    canceling: !terminal && (cancelPressed || row?.cancel_requested === true),
    cancel,
  };
}
