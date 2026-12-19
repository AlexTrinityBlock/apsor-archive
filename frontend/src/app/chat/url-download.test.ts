// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";

import type { UrlDownloadSchema } from "../generated-apis-types/schemas";
import {
  downloadAnnouncement,
  downloadBadge,
  downloadErrorLine,
  downloadLibraryHref,
  downloadMeter,
  downloadMetaParts,
  downloadName,
  downloadPercent,
  downloadState,
  durationPart,
  etaPart,
  hostOf,
  httpHref,
  isAttemptRestart,
  isStalled,
  newerDownloadRow,
  nextStallSince,
  readDownloadStep,
  reconnectDelay,
  redirectedHost,
  STALL_AFTER_MS,
  type DownloadFlags,
  type MetaFormatters,
} from "./url-download";

const MB = 1024 * 1024;

function row(patch: Partial<UrlDownloadSchema> = {}): UrlDownloadSchema {
  return {
    id: 7,
    status: "downloading",
    url: "https://example.org/files/annual-report-2025.pdf",
    final_url: null,
    host: "example.org",
    conversation_id: 3,
    folder_path: "/Downloads",
    file_name: "annual-report-2025.pdf",
    target_path: "/Downloads/annual-report-2025.pdf",
    bytes_done: 12 * MB,
    bytes_total: 48 * MB,
    progress_pct: 25,
    bytes_per_second: 3 * MB,
    mime_type: "application/pdf",
    file_id: null,
    ingest_job_id: null,
    ingest: null,
    error_code: null,
    error_detail: null,
    cancel_requested: false,
    attempts: 1,
    created_at: "2026-12-19T10:00:00Z",
    updated_at: "2026-12-19T10:00:05Z",
    started_at: "2026-12-19T10:00:01Z",
    finished_at: null,
    ...patch,
  };
}

const fmt: MetaFormatters = {
  formatBytes: (value) => `${Math.round(value / MB)}MB`,
  formatNumber: (value) => String(value),
};

const calm: DownloadFlags = { canceling: false, stale: false, stalled: false };

describe("readDownloadStep", () => {
  test("reads the id and queued snapshot from the result data", () => {
    const step = readDownloadStep({
      arguments: { url: "https://example.org/a.pdf", file_name: "mine.pdf" },
      data: { download_id: 7, download: row({ status: "queued", bytes_done: 0 }) },
    });
    expect(step.downloadId).toBe(7);
    expect(step.snapshot?.status).toBe("queued");
    expect(step.fileName).toBe("mine.pdf");
    expect(step.path).toBe("/Downloads/annual-report-2025.pdf");
  });

  test("falls back to the arguments before a row exists", () => {
    const step = readDownloadStep({ arguments: { url: "https://example.org/x" }, data: null });
    expect(step.downloadId).toBeNull();
    expect(step.snapshot).toBeNull();
    expect(step.url).toBe("https://example.org/x");
  });

  test("ignores a malformed snapshot", () => {
    const step = readDownloadStep({ arguments: null, data: { download: { id: "x" } } });
    expect(step.snapshot).toBeNull();
    expect(step.downloadId).toBeNull();
  });
});

describe("downloadName", () => {
  const empty = readDownloadStep({ arguments: null, data: null });

  test("prefers the row's name, then the requested name, then the URL", () => {
    expect(downloadName(row(), empty)).toBe("annual-report-2025.pdf");
    const asked = readDownloadStep({ arguments: { file_name: "mine.pdf" }, data: null });
    expect(downloadName(null, asked)).toBe("mine.pdf");
    const fromUrl = readDownloadStep({
      arguments: { url: "https://example.org/a/My%20File.zip?x=1" },
      data: null,
    });
    expect(downloadName(null, fromUrl)).toBe("My File.zip");
  });

  test("is null without any source", () => {
    expect(downloadName(null, empty)).toBeNull();
    const bare = readDownloadStep({ arguments: { url: "https://example.org/" }, data: null });
    expect(downloadName(null, bare)).toBeNull();
  });
});

describe("downloadState", () => {
  test("follows the row when there is one", () => {
    expect(downloadState({ status: "ok", errorCode: null }, row({ status: "ingesting" }))).toBe(
      "ingesting",
    );
    expect(downloadState({ status: "ok", errorCode: null }, row({ status: "ready" }))).toBe("ready");
  });

  test("reads the tool step without a row", () => {
    expect(downloadState({ status: "pending", errorCode: null }, null)).toBe("awaiting");
    expect(downloadState({ status: "running", errorCode: null }, null)).toBe("queued");
    expect(downloadState({ status: "error", errorCode: "declined_by_user" }, null)).toBe("declined");
    expect(
      downloadState({ status: "error", errorCode: "url_download_blocked_address" }, null),
    ).toBe("refused");
  });
});

describe("downloadPercent", () => {
  test("floors so 100 % means every byte is in", () => {
    expect(downloadPercent(row({ progress_pct: null, bytes_done: 999, bytes_total: 1000 }))).toBe(99);
    expect(downloadPercent(row({ progress_pct: 99.9 }))).toBe(99);
    expect(downloadPercent(row({ progress_pct: null, bytes_done: 1000, bytes_total: 1000 }))).toBe(100);
  });

  test("is null when the size is unknown or wrong", () => {
    expect(downloadPercent(row({ bytes_total: null, progress_pct: null }))).toBeNull();
    expect(downloadPercent(row({ bytes_total: 0 }))).toBeNull();
    expect(downloadPercent(row({ bytes_done: 2000, bytes_total: 1000 }))).toBeNull();
  });
});

describe("downloadMeter", () => {
  test("is determinate with a percent when the size is known", () => {
    const meter = downloadMeter("downloading", row());
    expect(meter?.determinate).toBe(true);
    expect(meter?.indeterminate).toBe(false);
    expect(meter?.showPercent).toBe(true);
    expect(meter?.fill).toBe(25);
    expect(meter?.valueNow).toBe(25);
    expect(meter?.valueTextKey).toBe("chat.urlDownload.valueDeterminate");
  });

  test("is indeterminate without a size and omits aria-valuenow", () => {
    const meter = downloadMeter("downloading", row({ bytes_total: null, progress_pct: null }));
    expect(meter?.indeterminate).toBe(true);
    expect(meter?.showPercent).toBe(false);
    expect(meter?.valueNow).toBeNull();
    expect(meter?.valueTextKey).toBe("chat.urlDownload.valueSoFar");
  });

  test("slides in moss while indexing and fills when ready", () => {
    const indexing = downloadMeter("ingesting", row({ status: "ingesting" }));
    expect(indexing?.indeterminate).toBe(true);
    expect(indexing?.indexing).toBe(true);
    const ready = downloadMeter("ready", row({ status: "ready" }));
    expect(ready?.fill).toBe(100);
    expect(ready?.valueNow).toBe(100);
    expect(ready?.showPercent).toBe(false);
  });

  test("freezes a stopped download and hides it before any byte", () => {
    expect(downloadMeter("failed", row({ status: "failed" }))?.fill).toBe(25);
    expect(downloadMeter("failed", row({ status: "failed", bytes_done: 0 }))).toBeNull();
    expect(downloadMeter("canceled", row({ status: "canceled", bytes_total: null }))?.fill).toBe(100);
  });

  test("shows nothing while awaiting, declined, or refused", () => {
    expect(downloadMeter("awaiting", row())).toBeNull();
    expect(downloadMeter("declined", row())).toBeNull();
    expect(downloadMeter("refused", row())).toBeNull();
  });
});

describe("downloadMetaParts", () => {
  test("names done of total, speed, and time left", () => {
    expect(downloadMetaParts("downloading", row(), calm, fmt)).toEqual([
      { key: "chat.urlDownload.metaOfTotal", vars: { done: "12MB", total: "48MB" } },
      { key: "chat.urlDownload.speed", vars: { size: "3MB" } },
      { key: "chat.urlDownload.etaSeconds", vars: { count: "15" } },
    ]);
  });

  test("shows bytes so far and speed without a size", () => {
    expect(
      downloadMetaParts("downloading", row({ bytes_total: null, progress_pct: null }), calm, fmt),
    ).toEqual([
      { key: "chat.urlDownload.metaSoFar", vars: { done: "12MB" } },
      { key: "chat.urlDownload.speed", vars: { size: "3MB" } },
    ]);
  });

  test("never shows a speed the server did not send", () => {
    const parts = downloadMetaParts("downloading", row({ bytes_per_second: null }), calm, fmt);
    expect(parts.map((part) => part.key)).toEqual(["chat.urlDownload.metaOfTotal"]);
  });

  test("says stalled, reconnecting, or nothing extra while canceling", () => {
    const keys = (flags: DownloadFlags) =>
      downloadMetaParts("downloading", row(), flags, fmt).map((part) => part.key);
    expect(keys({ ...calm, stalled: true })).toEqual([
      "chat.urlDownload.metaOfTotal",
      "chat.urlDownload.stalled",
    ]);
    expect(keys({ ...calm, stale: true })).toEqual([
      "chat.urlDownload.metaOfTotal",
      "chat.urlDownload.reconnecting",
    ]);
    expect(keys({ ...calm, canceling: true })).toEqual(["chat.urlDownload.metaOfTotal"]);
  });

  test("covers queued, indexing, ready, and stopped", () => {
    expect(downloadMetaParts("queued", row({ status: "queued" }), calm, fmt)).toEqual([
      { key: "chat.urlDownload.queuedMeta" },
    ]);
    expect(downloadMetaParts("ingesting", row({ status: "ingesting" }), calm, fmt)).toEqual([
      { key: "chat.urlDownload.metaSaved", vars: { size: "12MB" } },
    ]);
    expect(
      downloadMetaParts(
        "ready",
        row({ status: "ready", finished_at: "2026-12-19T10:00:13Z" }),
        calm,
        fmt,
      ),
    ).toEqual([
      { key: null, text: "12MB" },
      { key: "chat.urlDownload.tookSeconds", vars: { count: "12" } },
    ]);
    expect(downloadMetaParts("failed", row({ status: "failed", bytes_done: 0 }), calm, fmt)).toEqual([]);
    expect(
      downloadMetaParts("canceled", row({ status: "canceled", bytes_total: null }), calm, fmt),
    ).toEqual([{ key: null, text: "12MB" }]);
  });
});

describe("etaPart and durationPart", () => {
  const n = (value: number) => String(value);

  test("hides less than a second and non-finite values", () => {
    expect(etaPart(0.5, n)).toBeNull();
    expect(etaPart(Number.POSITIVE_INFINITY, n)).toBeNull();
    expect(etaPart(Number.NaN, n)).toBeNull();
  });

  test("rounds seconds up, by 5 s from 10 s", () => {
    expect(etaPart(3.2, n)).toEqual({ key: "chat.urlDownload.etaSeconds", vars: { count: "4" } });
    expect(etaPart(11, n)).toEqual({ key: "chat.urlDownload.etaSeconds", vars: { count: "15" } });
    expect(etaPart(56, n)).toEqual({ key: "chat.urlDownload.etaMinutes", vars: { count: "1" } });
  });

  test("uses minutes, then hours and minutes", () => {
    expect(etaPart(61, n)).toEqual({ key: "chat.urlDownload.etaMinutes", vars: { count: "2" } });
    expect(etaPart(3600, n)).toEqual({
      key: "chat.urlDownload.etaHours",
      vars: { hours: "1", minutes: "0" },
    });
    expect(etaPart(3600 + 125, n)).toEqual({
      key: "chat.urlDownload.etaHours",
      vars: { hours: "1", minutes: "3" },
    });
    expect(etaPart(2 * 3600 - 10, n)).toEqual({
      key: "chat.urlDownload.etaHours",
      vars: { hours: "2", minutes: "0" },
    });
  });

  test("names a duration without the 5 s step", () => {
    expect(durationPart(12.2, n, false)).toEqual({
      key: "chat.urlDownload.tookSeconds",
      vars: { count: "13" },
    });
    expect(durationPart(0.2, n, false)).toEqual({
      key: "chat.urlDownload.tookSeconds",
      vars: { count: "1" },
    });
  });
});

describe("links and hosts", () => {
  test("keeps punycode hosts and only links http(s)", () => {
    expect(hostOf("https://xn--bcher-kva.example/a")).toBe("xn--bcher-kva.example");
    expect(hostOf("not a url")).toBeNull();
    expect(httpHref("https://example.org/a")).toBe("https://example.org/a");
    expect(httpHref("javascript:alert(1)")).toBeNull();
    expect(httpHref("ftp://example.org/a")).toBeNull();
  });

  test("names a redirect only to another host", () => {
    expect(redirectedHost(row({ final_url: "https://cdn.example.net/a.pdf" }))).toBe("cdn.example.net");
    expect(redirectedHost(row({ final_url: "https://example.org/b.pdf" }))).toBeNull();
    expect(redirectedHost(row())).toBeNull();
  });

  test("opens the file, else its folder", () => {
    const step = readDownloadStep({ arguments: null, data: null });
    expect(downloadLibraryHref(row({ file_id: 42 }), step)).toContain("/files/42");
    expect(downloadLibraryHref(row(), step)).toContain("Downloads");
    expect(downloadLibraryHref(null, step)).toBeNull();
  });
});

describe("badges and error lines", () => {
  test("gives every state a word", () => {
    expect(downloadBadge("ready")).toEqual({ key: "chat.urlDownload.badgeReady", tone: "moss" });
    expect(downloadBadge("refused").tone).toBe("vermilion");
    expect(downloadBadge("declined").key).toBe("chat.approval.files.declined");
  });

  test("maps error codes, with the limit when known", () => {
    expect(downloadErrorLine("url_download_timeout", null).key).toBe("chat.urlDownload.error.timeout");
    expect(downloadErrorLine("url_download_too_large", 1024)).toEqual({
      key: "chat.urlDownload.error.tooLarge",
      limit: 1024,
    });
    expect(downloadErrorLine("url_download_too_large", null).key).toBe(
      "chat.urlDownload.error.tooLargePlain",
    );
    expect(downloadErrorLine("ingest_parse_failed", null).key).toBe("chat.urlDownload.error.failed");
    expect(downloadErrorLine(null, null).key).toBe("chat.urlDownload.error.failed");
  });
});

describe("live row rules", () => {
  test("keeps the newer row and accepts an equal one", () => {
    const older = row({ updated_at: "2026-12-19T10:00:01Z" });
    const newer = row({ updated_at: "2026-12-19T10:00:02Z" });
    expect(newerDownloadRow(older, newer)).toBe(newer);
    expect(newerDownloadRow(newer, older)).toBe(newer);
    const same = row({ updated_at: newer.updated_at, status: "ingesting" });
    expect(newerDownloadRow(newer, same)).toBe(same);
    expect(newerDownloadRow(null, older)).toBe(older);
  });

  test("detects a restarted attempt", () => {
    expect(isAttemptRestart(row(), row({ bytes_done: 10 }))).toBe(true);
    expect(isAttemptRestart(row(), row({ bytes_done: 13 * MB }))).toBe(false);
    expect(isAttemptRestart(null, row())).toBe(false);
  });

  test("tracks a stall only while downloading without speed", () => {
    const slow = row({ bytes_per_second: 0 });
    expect(nextStallSince(null, slow, 100)).toBe(100);
    expect(nextStallSince(100, slow, 900)).toBe(100);
    expect(nextStallSince(100, row(), 900)).toBeNull();
    expect(nextStallSince(100, row({ status: "ingesting", bytes_per_second: null }), 900)).toBeNull();
    expect(isStalled(100, 100 + STALL_AFTER_MS)).toBe(true);
    expect(isStalled(100, 100 + STALL_AFTER_MS - 1)).toBe(false);
    expect(isStalled(null, 1e9)).toBe(false);
  });

  test("announces live transitions, never the first row", () => {
    expect(downloadAnnouncement(null, "ready")).toBeNull();
    expect(downloadAnnouncement("queued", "downloading")).toBe("chat.urlDownload.announce.started");
    expect(downloadAnnouncement("downloading", "downloading")).toBeNull();
    expect(downloadAnnouncement("ingesting", "ready")).toBe("chat.urlDownload.announce.ready");
    expect(downloadAnnouncement("downloading", "canceled")).toBe("chat.urlDownload.announce.canceled");
  });

  test("backs off reconnects up to 15 s", () => {
    expect(reconnectDelay(0)).toBe(1_000);
    expect(reconnectDelay(2)).toBe(4_000);
    expect(reconnectDelay(10)).toBe(15_000);
  });
});
