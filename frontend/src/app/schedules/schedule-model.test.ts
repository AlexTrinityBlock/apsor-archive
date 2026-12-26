// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";

import type { MyModelAssignmentSchema } from "../generated-apis-types/schemas";
import {
  modelFieldVisible,
  scheduleModelLabel,
  scheduleModelOptions,
  scheduleSlot,
} from "./schedule-model";

function assignment(patch: Partial<MyModelAssignmentSchema> = {}): MyModelAssignmentSchema {
  return {
    chat_provider_config_id: 1,
    chat_provider_label: "Opus",
    schedule_provider_config_id: null,
    schedule_provider_label: null,
    selectable_endpoints: [{ id: 1, label: "Opus", model: "claude-opus" }],
    ...patch,
  } as MyModelAssignmentSchema;
}

describe("schedule model", () => {
  test("Default is the schedule slot, which follows the primary while empty", () => {
    expect(scheduleSlot(assignment())).toEqual({ id: 1, label: "Opus" });
    expect(
      scheduleSlot(assignment({ schedule_provider_config_id: 2, schedule_provider_label: "Flash" })),
    ).toEqual({ id: 2, label: "Flash" });
    expect(scheduleSlot(undefined)).toEqual({ id: null, label: null });
  });

  test("the field shows with two distinct choices or a stored choice", () => {
    const one = scheduleModelOptions(assignment());
    expect(modelFieldVisible(one, null, 1)).toBe(false);
    expect(modelFieldVisible(one, 9, 1)).toBe(true);
    const two = scheduleModelOptions(
      assignment({
        selectable_endpoints: [
          { id: 1, label: "Opus", model: "claude-opus" },
          { id: 2, label: "Flash", model: "flash" },
          { id: 2, label: "Flash", model: "flash" },
        ],
      }),
    );
    expect(two).toHaveLength(2);
    expect(modelFieldVisible(two, null, 1)).toBe(true);
  });

  test("a stored choice reads as chosen, Default, or unavailable", () => {
    const options = [{ id: 2, label: "Flash" }];
    expect(scheduleModelLabel(options, null, "Opus")).toEqual({ kind: "default", label: "Opus" });
    expect(scheduleModelLabel(options, 2, "Opus")).toEqual({ kind: "chosen", label: "Flash" });
    expect(scheduleModelLabel(options, 5, "Opus")).toEqual({ kind: "unavailable", label: "#5" });
  });
});
