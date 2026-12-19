// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";

import { parseUrlDownloadFrame, readUrlDownloadRow } from "./url-download-stream";

const frame = {
  id: 7,
  status: "downloading",
  url: "https://example.org/a.pdf",
  final_url: null,
  host: "example.org",
  conversation_id: 3,
  folder_path: "/Downloads",
  file_name: "a.pdf",
  target_path: "/Downloads/a.pdf",
  bytes_done: 10,
  bytes_total: null,
  progress_pct: null,
  bytes_per_second: 5,
  mime_type: null,
  file_id: null,
  ingest_job_id: null,
  ingest: null,
  error_code: null,
  error_detail: null,
  cancel_requested: false,
  attempts: 1,
  created_at: "2026-12-19T10:00:00Z",
  updated_at: "2026-12-19T10:00:01Z",
  started_at: "2026-12-19T10:00:00Z",
  finished_at: null,
};

describe("parseUrlDownloadFrame", () => {
  test("reads snapshot and progress frames as whole rows", () => {
    const data = JSON.stringify(frame);
    expect(parseUrlDownloadFrame({ event: "snapshot", data })).toEqual(frame);
    expect(parseUrlDownloadFrame({ event: "progress", data })?.bytes_total).toBeNull();
  });

  test("ignores other events and malformed data", () => {
    expect(parseUrlDownloadFrame({ event: "message", data: JSON.stringify(frame) })).toBeNull();
    expect(parseUrlDownloadFrame({ event: "progress", data: "{" })).toBeNull();
    expect(
      parseUrlDownloadFrame({ event: "progress", data: JSON.stringify({ ...frame, status: "lost" }) }),
    ).toBeNull();
  });
});

describe("readUrlDownloadRow", () => {
  test("needs an id, status, byte count, and update time", () => {
    expect(readUrlDownloadRow({ ...frame, id: "7" })).toBeNull();
    expect(readUrlDownloadRow({ ...frame, bytes_done: null })).toBeNull();
    expect(readUrlDownloadRow({ ...frame, updated_at: null })).toBeNull();
    expect(readUrlDownloadRow(null)).toBeNull();
  });

  test("defaults optional fields", () => {
    const row = readUrlDownloadRow({
      id: 1,
      status: "queued",
      bytes_done: 0,
      updated_at: "2026-12-19T10:00:00Z",
    });
    expect(row?.bytes_total).toBeNull();
    expect(row?.created_at).toBe("2026-12-19T10:00:00Z");
    expect(row?.cancel_requested).toBe(false);
  });

  test("reads the ingest progress and drops a malformed one", () => {
    const ingest = {
      stage: "contextualizing",
      chunks_total: 549,
      contextualized: 312,
      embedded: null,
      context_skipped: false,
    };
    expect(readUrlDownloadRow({ ...frame, ingest })?.ingest).toEqual(ingest);
    expect(readUrlDownloadRow({ ...frame, ingest: { ...ingest, stage: "lost" } })?.ingest).toBeNull();
    expect(readUrlDownloadRow({ ...frame, ingest: "x" })?.ingest).toBeNull();
    expect(readUrlDownloadRow({ ...frame, ingest: undefined })?.ingest).toBeNull();
  });
});
