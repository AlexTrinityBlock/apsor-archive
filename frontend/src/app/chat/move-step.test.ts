// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";

import type { Translate } from "../i18n";
import {
  isNameTaken,
  moveRefusalLine,
  moveStepBadge,
  moveStepState,
  moveStepTitle,
  readMoveStep,
} from "./move-step";
import { toolStepLabel } from "./tool-label";

describe("move step", () => {
  test("maps the status and error code to a state", () => {
    expect(moveStepState(null, null)).toBe("working");
    expect(moveStepState("ok", null)).toBe("done");
    expect(moveStepState("error", "move_name_taken")).toBe("refused");
    expect(moveStepState("error", "move_into_itself")).toBe("refused");
    expect(moveStepState("error", "declined_by_user")).toBe("declined");
    expect(moveStepState("error", "tool_execution_failed")).toBe("failed");
  });

  test("reads a moved folder with created folders and a merge", () => {
    const content = readMoveStep(
      { from_path: "/Inbox/Trip", to_path: "/Photos/2024/Trip" },
      {
        kind: "folder",
        from_path: "/Inbox/Trip",
        to_path: "/Photos/2024/Trip",
        file_id: null,
        moved_files: 12,
        moved_folders: 3,
        merge_into: "/Photos/2024/Trip",
        created_folders: ["/Photos/2024"],
        created_folder_count: 1,
      },
    );
    expect(content).toMatchObject({
      kind: "folder",
      movedFiles: 12,
      movedFolders: 3,
      mergeInto: "/Photos/2024/Trip",
      createdFolderCount: 1,
    });
    expect(moveStepTitle(content, "done")).toBe("chat.moveStep.movedFolder");
    expect(moveStepBadge("done")).toEqual({ key: "chat.moveStep.badgeMoved", tone: "moss" });
  });

  test("an empty folder and a file read their own titles", () => {
    const empty = readMoveStep(null, { kind: "folder", moved_files: 0, moved_folders: 1 });
    expect(moveStepTitle(empty, "done")).toBe("chat.moveStep.movedEmptyFolder");
    const file = readMoveStep(null, { kind: "file", file_id: 7, moved_files: 1 });
    expect(file.fileId).toBe(7);
    expect(moveStepTitle(file, "done")).toBe("chat.moveStep.movedFile");
  });

  test("falls back to the arguments and lists taken names", () => {
    const refused = readMoveStep(
      { from_path: "/A", to_path: "/B" },
      { error_code: "move_name_taken", collisions: ["/B/x.txt", "/B/y.txt"] },
    );
    expect(refused.fromPath).toBe("/A");
    expect(refused.toPath).toBe("/B");
    expect(refused.collisions).toEqual(["/B/x.txt", "/B/y.txt"]);
    expect(refused.accessGained).toEqual([]);
    const shared = readMoveStep(null, { kind: "file", access_gained: ["Bob"], access_lost: ["Ada"] });
    expect(shared.accessGained).toEqual(["Bob"]);
    expect(shared.accessLost).toEqual(["Ada"]);
    expect(isNameTaken("move_name_taken")).toBe(true);
    expect(moveStepTitle(refused, "refused")).toBe("chat.moveStep.notMoved");
    expect(moveStepBadge("refused").tone).toBe("ochre");
    expect(moveStepBadge("declined").key).toBe("chat.approval.files.declined");
  });

  test("explains known refusals in one line", () => {
    expect(moveRefusalLine("move_destination_is_folder")).toBe("chat.moveStep.destinationIsFolder");
    expect(moveRefusalLine("move_root")).toBe("chat.moveStep.root");
    expect(moveRefusalLine("move_busy")).toBe("chat.moveStep.busy");
    expect(moveRefusalLine("approval_stale")).toBe("chat.moveStep.stale");
    expect(moveStepState("error", "move_busy")).toBe("refused");
    expect(moveStepState("error", "approval_stale")).toBe("refused");
    expect(moveRefusalLine("something_else")).toBeNull();
    expect(moveRefusalLine(null)).toBeNull();
  });

  test("labels the step as Move", () => {
    const t = ((key: string) => key) as Translate;
    expect(toolStepLabel("move_file_directory", null, t)).toBe("chat.moveStep.label");
  });
});
