// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";

import type { Translate } from "../i18n";
import { toolStepLabel } from "./tool-label";

const t = ((key: string) => key) as Translate;

describe("toolStepLabel", () => {
  test("names the presented resource instead of the raw tool", () => {
    expect(toolStepLabel("present_resource", "memory", t)).toBe(
      "chat.resource.presentedMemory",
    );
    expect(toolStepLabel("present_resource", "file", t)).toBe(
      "chat.resource.presentedFile",
    );
  });

  test("keeps the technical tool name when no resource type is known", () => {
    expect(toolStepLabel("present_resource", null, t)).toBe("present_resource");
    expect(toolStepLabel("read_file", "file", t)).toBe("read_file");
  });

  test("names a download step", () => {
    expect(toolStepLabel("download_url", null, t)).toBe("chat.urlDownload.label");
  });

  test("names the tool search steps", () => {
    expect(toolStepLabel("search_tools", null, t)).toBe(
      "chat.toolSearch.searchLabel",
    );
    expect(toolStepLabel("get_tools", null, t)).toBe("chat.toolSearch.getLabel");
    expect(toolStepLabel("call_tool", null, t)).toBe("call_tool");
  });

  test("names each schedule action", () => {
    expect(toolStepLabel("manage_schedule", null, t, { action: "create" })).toBe(
      "chat.scheduleStep.create",
    );
    expect(toolStepLabel("manage_schedule", null, t, { action: "update" })).toBe(
      "chat.scheduleStep.update",
    );
    expect(toolStepLabel("manage_schedule", null, t, { action: "delete" })).toBe(
      "chat.scheduleStep.delete",
    );
    expect(toolStepLabel("manage_schedule", null, t, { action: "get" })).toBe(
      "chat.scheduleStep.get",
    );
    expect(toolStepLabel("manage_schedule", null, t, { action: "list" })).toBe(
      "chat.scheduleStep.list",
    );
    expect(toolStepLabel("manage_schedule", null, t)).toBe("chat.scheduleStep.list");
  });

  test("falls back to the generic result label for a missing tool", () => {
    expect(toolStepLabel(null, null, t)).toBe("chat.tool.resultFallback");
  });
});

describe("toolStepLabel for Google tools", () => {
  test("Gmail and Calendar tools read as plain actions", () => {
    expect(toolStepLabel("gmail_send", null, t)).toBe("chat.googleStep.gmail_send");
    expect(toolStepLabel("calendar_list_events", null, t)).toBe(
      "chat.googleStep.calendar_list_events",
    );
  });
});
