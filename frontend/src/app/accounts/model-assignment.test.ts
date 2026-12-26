// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";

import type {
  ChatEndpointSchema,
  ModelAssignmentSchema,
} from "../generated-apis-types/schemas";
import {
  assignmentPayload,
  grantedPayload,
  inheritsFrom,
  initialSelection,
  selectableRows,
  selectableSummary,
  type Selection,
} from "./model-assignment";

const EMPTY: Selection = {
  primary: "",
  primaryBackup: "",
  schedule: "",
  scheduleBackup: "",
  auxiliary: "",
  auxiliaryBackup: "",
};

function endpoint(id: number, label: string): ChatEndpointSchema {
  return { id, label, model: `${label.toLowerCase()}-model` } as ChatEndpointSchema;
}

describe("inheritance", () => {
  test("schedule and auxiliary inherit the primary when empty", () => {
    expect(inheritsFrom(EMPTY, "schedule")).toBe("primary");
    expect(inheritsFrom(EMPTY, "auxiliary")).toBe("primary");
    expect(inheritsFrom(EMPTY, "primary")).toBeNull();
  });

  test("a backup inherits the primary backup only while its slot inherits", () => {
    expect(inheritsFrom(EMPTY, "scheduleBackup")).toBe("primaryBackup");
    expect(inheritsFrom({ ...EMPTY, schedule: "4" }, "scheduleBackup")).toBeNull();
    expect(inheritsFrom({ ...EMPTY, auxiliary: "4" }, "auxiliaryBackup")).toBeNull();
  });
});

describe("payload", () => {
  test("sends every slot and the grants not already assigned", () => {
    const selection: Selection = { ...EMPTY, primary: "1", schedule: "2", scheduleBackup: "3" };
    expect(assignmentPayload(selection, 90_000, new Set([5, 2, 4]))).toEqual({
      chat_provider_config_id: 1,
      chat_backup_provider_config_id: null,
      schedule_provider_config_id: 2,
      schedule_backup_provider_config_id: 3,
      aux_provider_config_id: null,
      aux_backup_provider_config_id: null,
      granted_endpoint_ids: [4, 5],
      compaction_threshold_tokens: 90_000,
    });
    expect(grantedPayload(new Set([1]), { ...EMPTY, primary: "1" })).toEqual([]);
  });

  test("the stored assignment opens as the selection", () => {
    const stored = {
      chat_provider_config_id: 1,
      chat_backup_provider_config_id: null,
      schedule_provider_config_id: 2,
      schedule_backup_provider_config_id: null,
      aux_provider_config_id: null,
      aux_backup_provider_config_id: 6,
    } as ModelAssignmentSchema;
    expect(initialSelection(stored)).toEqual({
      ...EMPTY,
      primary: "1",
      schedule: "2",
      auxiliaryBackup: "6",
    });
  });
});

describe("selectable checklist", () => {
  test("assigned endpoints are checked and locked; grants are checked", () => {
    const rows = selectableRows(
      [endpoint(1, "Opus"), endpoint(2, "Flash"), endpoint(3, "Sonnet")],
      new Set([3]),
      [3],
      { ...EMPTY, primary: "1" },
    );
    expect(rows.map((row) => [row.id, row.assigned, row.checked])).toEqual([
      [1, true, true],
      [2, false, false],
      [3, false, true],
    ]);
  });

  test("a stored grant that is no longer usable stays until unchecked", () => {
    const usable = [endpoint(1, "Opus")];
    const kept = selectableRows(usable, new Set([9]), [9], { ...EMPTY, primary: "1" });
    expect(kept.at(-1)).toMatchObject({ id: 9, unavailable: true, checked: true });
    const removed = selectableRows(usable, new Set(), [9], { ...EMPTY, primary: "1" });
    expect(removed.map((row) => row.id)).toEqual([1]);
  });

  test("the card summary lists up to three extra labels and a count", () => {
    const stored = {
      chat_provider_config_id: 1,
      chat_backup_provider_config_id: null,
      schedule_provider_config_id: null,
      schedule_backup_provider_config_id: null,
      aux_provider_config_id: null,
      aux_backup_provider_config_id: null,
      granted_endpoint_ids: [1, 2, 3, 4, 5],
    } as unknown as ModelAssignmentSchema;
    const labels: Record<number, string> = { 2: "B", 3: "C", 4: "D" };
    expect(selectableSummary(stored, (id) => labels[id] ?? null)).toEqual({
      labels: ["B", "C", "D"],
      more: 1,
    });
  });
});
