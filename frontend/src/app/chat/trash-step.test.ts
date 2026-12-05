// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";

import type { Translate } from "../i18n";
import { toolStepLabel } from "./tool-label";
import {
  readTrashStep,
  trashStepBadge,
  trashStepLink,
  trashStepState,
  trashStepTitle,
} from "./trash-step";

describe("trash step", () => {
  test("maps the tool status to a state", () => {
    expect(trashStepState(null)).toBe("working");
    expect(trashStepState("running")).toBe("working");
    expect(trashStepState("ok")).toBe("done");
    expect(trashStepState("error")).toBe("failed");
  });

  test("reads a delete and links to the focused entry", () => {
    const content = readTrashStep(
      { action: "delete", path: "/Photos/Beach" },
      {
        action: "delete",
        entry_count: 1,
        entries: [
          {
            entry_id: 9,
            kind: "folder",
            name: "Beach",
            original_path: "/Photos/Beach",
            original_parent: "/Photos",
            file_count: 12,
          },
        ],
      },
    );
    expect(content.items).toHaveLength(1);
    expect(content.items[0]).toMatchObject({ name: "Beach", parent: "/Photos", fileCount: 12 });
    expect(trashStepTitle(content, "done")).toBe("chat.trashStep.setFolder");
    expect(trashStepBadge(content, "done")).toEqual({
      key: "chat.trashStep.badgeSet",
      tone: "moss",
    });
    expect(trashStepLink(content)).toBe("/trash?view=location&loc=%2FPhotos&focus=9");
  });

  test("a folder delete by path reads its own title and counts", () => {
    const content = readTrashStep(
      { action: "delete", path: "/Work/Old drafts" },
      {
        action: "delete",
        by: "path",
        entry_count: 1,
        deleted_files: 48,
        deleted_folders: 6,
        entries: [
          {
            entry_id: 5,
            kind: "folder",
            name: "Old drafts",
            original_path: "/Work/Old drafts",
            original_parent: "/Work",
            file_count: 48,
          },
        ],
      },
    );
    expect(content).toMatchObject({ byPath: true, deletedFiles: 48, deletedFolders: 6 });
    expect(trashStepTitle(content, "done")).toBe("chat.trashStep.setFolder");
    const running = readTrashStep({ action: "delete", path: "/Work/Old drafts" }, null);
    expect(trashStepTitle(running, "working")).toBe("chat.trashStep.settingFolder");
    const runningFile = readTrashStep({ action: "delete", path: "/Work/a.pdf" }, null);
    expect(trashStepTitle(runningFile, "working")).toBe("chat.trashStep.setting");
  });

  test("a delete by file id and a declined change", () => {
    const byId = readTrashStep({ action: "delete", file_id: 42 }, null);
    expect(byId.fileId).toBe(42);
    expect(byId.byPath).toBe(false);
    expect(trashStepState("error", "declined_by_user")).toBe("declined");
    expect(trashStepTitle(byId, "declined")).toBe("chat.trashStep.declinedTitle");
    expect(trashStepBadge(byId, "declined")).toEqual({
      key: "chat.trashStep.badgeDeclined",
      tone: "neutral",
    });
  });

  test("counts a list's location rows with its items", () => {
    const content = readTrashStep(
      { action: "list", path: "/Photos" },
      {
        action: "list",
        path: "/Photos",
        count: 1,
        location_count: 2,
        entries: [{ entry_id: 4, kind: "file", name: "a.jpg", original_path: "/Photos/a.jpg" }],
      },
    );
    expect(content.count).toBe(3);
    expect(trashStepLink(content)).toBe("/trash?view=location&loc=%2FPhotos");
  });

  test("falls back to the arguments while running or failed", () => {
    const running = readTrashStep({ action: "restore", id: "F3" }, null);
    expect(running.action).toBe("restore");
    expect(trashStepTitle(running, "working")).toBe("chat.trashStep.restoring");
    expect(trashStepTitle(running, "failed")).toBe("chat.trashStep.failedRestore");
    const many = readTrashStep({ action: "delete" }, { action: "delete", entry_count: 3 });
    expect(trashStepTitle(many, "done")).toBe("chat.trashStep.setMany");
    expect(trashStepLink(many)).toBe("/trash?view=recent");
  });

  test("reads a search and keeps the query in the link", () => {
    const content = readTrashStep(
      { action: "search", query: "invoice" },
      {
        action: "search",
        query: "invoice",
        count: 1,
        hits: [{ kind: "file", name: "Invoice.pdf", original_path: "/Trip/Invoice.pdf" }],
      },
    );
    expect(content.count).toBe(1);
    expect(content.items[0]?.parent).toBe("/Trip");
    expect(trashStepTitle(content, "done")).toBe("chat.trashStep.looked");
    expect(trashStepLink(content)).toBe("/trash?q=invoice");
  });

  test("labels the chip with the human name", () => {
    const t = ((key: string) => key) as Translate;
    expect(toolStepLabel("trash", null, t)).toBe("chat.trashStep.label");
  });
});
