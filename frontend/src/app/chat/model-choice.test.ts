// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";

import type { MyModelAssignmentSchema } from "../generated-apis-types/schemas";
import {
  buttonText,
  choiceOptions,
  conversationDefault,
  createEndpointField,
  endpointInUse,
  menuEntries,
  pickerVisible,
  resolveChoice,
} from "./model-choice";

function assignment(patch: Partial<MyModelAssignmentSchema> = {}): MyModelAssignmentSchema {
  return {
    chat_provider_config_id: 1,
    chat_provider_label: "Opus",
    effective_chat_model: "claude-opus",
    schedule_provider_config_id: null,
    schedule_provider_label: null,
    effective_schedule_model: "claude-opus",
    selectable_endpoints: [
      { id: 1, label: "Opus", model: "claude-opus" },
      { id: 2, label: "Flash", model: "deepseek-flash" },
    ],
    ...patch,
  } as MyModelAssignmentSchema;
}

const OPUS = { id: 1, label: "Opus", model: "claude-opus" };
const FLASH = { id: 2, label: "Flash", model: "deepseek-flash" };

describe("conversationDefault", () => {
  test("a normal conversation defaults to the primary slot", () => {
    expect(conversationDefault(assignment(), false)).toEqual({
      id: 1,
      label: "Opus",
      model: "claude-opus",
    });
  });

  test("a schedule's conversation defaults to the schedule slot", () => {
    const set = assignment({
      schedule_provider_config_id: 2,
      schedule_provider_label: "Flash",
      effective_schedule_model: "deepseek-flash",
    });
    expect(conversationDefault(set, true)).toEqual({
      id: 2,
      label: "Flash",
      model: "deepseek-flash",
    });
    // An empty schedule slot follows the primary.
    expect(conversationDefault(assignment(), true).label).toBe("Opus");
    expect(conversationDefault(undefined, true).id).toBeNull();
  });
});

describe("pickerVisible", () => {
  test("Default and its own endpoint count as one choice", () => {
    expect(pickerVisible([OPUS], null, 1)).toBe(false);
    expect(pickerVisible([OPUS, FLASH], null, 1)).toBe(true);
  });

  test("Default to an endpoint outside the list is a choice of its own", () => {
    expect(pickerVisible([FLASH], null, 1)).toBe(true);
    expect(pickerVisible([], null, null)).toBe(false);
  });

  test("a stored choice always shows the picker, even when unavailable", () => {
    expect(pickerVisible([], 9, 1)).toBe(true);
  });

  test("options are deduplicated by id", () => {
    const duplicated = assignment({
      selectable_endpoints: [
        { id: 1, label: "Opus", model: "claude-opus" },
        { id: 1, label: "Opus", model: "claude-opus" },
      ],
    });
    expect(choiceOptions(duplicated)).toEqual([OPUS]);
    expect(pickerVisible(choiceOptions(duplicated), null, 1)).toBe(false);
  });
});

describe("button text and the endpoint in use", () => {
  const fallback = { id: 1, label: "Opus", model: "claude-opus" };

  test("Default names the default endpoint", () => {
    const resolved = resolveChoice([OPUS, FLASH], null, fallback);
    expect(buttonText(resolved)).toEqual({ kind: "default", label: "Opus" });
    expect(endpointInUse(resolved)).toEqual({ label: "Opus", model: "claude-opus" });
  });

  test("a choice names its endpoint", () => {
    const resolved = resolveChoice([OPUS, FLASH], 2, fallback);
    expect(buttonText(resolved)).toEqual({ kind: "chosen", label: "Flash" });
    expect(endpointInUse(resolved)).toEqual({ label: "Flash", model: "deepseek-flash" });
  });

  test("a revoked choice is unavailable, named by its last label or its id", () => {
    const resolved = resolveChoice([OPUS], 2, fallback);
    expect(buttonText(resolved, "deepseek-flash")).toEqual({
      kind: "unavailable",
      label: "deepseek-flash",
    });
    expect(buttonText(resolved)).toEqual({ kind: "unavailable", label: "#2" });
  });
});

describe("menuEntries", () => {
  const fallback = { id: 1, label: "Opus", model: "claude-opus" };

  test("Default first, then each option, with the stored choice checked", () => {
    expect(menuEntries([OPUS, FLASH], 2, fallback)).toEqual([
      { kind: "default", checked: false, detail: "Opus · claude-opus" },
      { kind: "option", id: 1, checked: false, label: "Opus", detail: "claude-opus" },
      { kind: "option", id: 2, checked: true, label: "Flash", detail: "deepseek-flash" },
    ]);
  });

  test("an unavailable choice is listed last", () => {
    const entries = menuEntries([OPUS], 9, fallback, "old-model");
    expect(entries[0]).toEqual({ kind: "default", checked: false, detail: "Opus · claude-opus" });
    expect(entries.at(-1)).toEqual({ kind: "unavailable", id: 9, label: "old-model" });
  });

  test("Default without a resolved endpoint has no detail", () => {
    const entries = menuEntries([], null, { id: null, label: null, model: null });
    expect(entries).toEqual([{ kind: "default", checked: true, detail: null }]);
  });
});

describe("createEndpointField", () => {
  test("only a real choice is sent on create", () => {
    expect(createEndpointField(null)).toEqual({});
    expect(createEndpointField(4)).toEqual({ chat_endpoint_id: 4 });
  });
});
