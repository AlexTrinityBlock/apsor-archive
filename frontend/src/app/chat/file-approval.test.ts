// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";

import type { AgentApprovalSchema } from "../generated-apis-types/schemas";
import {
  diffLines,
  isDeclined,
  isFileApprovalTool,
  readDownloadPreview,
  readMovePreview,
  readTrashPreview,
  readWritePreview,
} from "./file-approval";

function approval(
  toolName: string,
  preview: Record<string, unknown>,
  args: Record<string, unknown> = {},
): AgentApprovalSchema {
  return {
    arguments: args,
    conversation_id: 1,
    created_at: "2026-12-05T00:00:00Z",
    id: 9,
    preview,
    requested_at: "2026-12-05T00:00:00Z",
    resolved_at: null,
    resolved_by_entry_id: null,
    run_id: 3,
    status: "pending",
    tool_call_id: "call-1",
    tool_name: toolName,
  } as AgentApprovalSchema;
}

describe("file approval previews", () => {
  test("knows which tools use the file cards", () => {
    expect(isFileApprovalTool("text_edit")).toBe(true);
    expect(isFileApprovalTool("move_file_directory")).toBe(true);
    expect(isFileApprovalTool("trash")).toBe(true);
    expect(isFileApprovalTool("download_url")).toBe(true);
    expect(isFileApprovalTool("save_memory")).toBe(false);
    expect(isDeclined("declined_by_user")).toBe(true);
    expect(isDeclined("memory_rejected")).toBe(false);
  });

  test("reads an edit with its exact text and diff", () => {
    const preview = readWritePreview(
      approval("text_edit", {
        mode: "file_write",
        action: "edit",
        path: "/Notes/plan.md",
        file_id: 482,
        next_version: 4,
        lines_removed: 2,
        lines_added: 3,
        old_str: "## Next week\n- call the bank",
        new_str: "## Next week (updated)\n- call the bank on Monday\n- book the dentist",
        old_str_truncated: false,
        new_str_truncated: true,
      }),
    );
    expect(preview).toMatchObject({
      action: "edit",
      fileId: 482,
      nextVersion: 4,
      linesRemoved: 2,
      linesAdded: 3,
      truncated: true,
    });
    const lines = diffLines(preview.oldStr, preview.newStr);
    expect(lines.map((line) => line.sign)).toEqual(["-", "-", "+", "+", "+"]);
    expect(lines[0]?.text).toBe("## Next week");
  });

  test("keeps whitespace-only text and falls back to the arguments", () => {
    const preview = readWritePreview(
      approval("text_edit", { action: "create" }, { path: "/A/b.md", old_str: "", new_str: "  " }),
    );
    expect(preview.action).toBe("create");
    expect(preview.path).toBe("/A/b.md");
    expect(preview.newStr).toBe("  ");
  });

  test("reads a folder move with created folders and a merge", () => {
    const preview = readMovePreview(
      approval("move_file_directory", {
        kind: "folder",
        file_id: null,
        from_path: "/Inbox/Trip photos",
        to_path: "/Photos/2024/Trip",
        files: 48,
        folders: 3,
        merge_into: "/Photos/2024/Trip",
        folders_to_create: ["/Photos/2024"],
      }),
    );
    expect(preview).toMatchObject({
      kind: "folder",
      files: 48,
      folders: 3,
      mergeInto: "/Photos/2024/Trip",
      foldersToCreate: ["/Photos/2024"],
      accessGained: [],
      accessLost: [],
    });
  });

  test("reads who gains and loses access through a shared folder", () => {
    const preview = readMovePreview(
      approval("move_file_directory", {
        kind: "file",
        from_path: "/Inbox/a.md",
        to_path: "/Shared/a.md",
        access_gained: ["Bob Lee", 7],
        access_lost: ["Ada"],
      }),
    );
    expect(preview.accessGained).toEqual(["Bob Lee"]);
    expect(preview.accessLost).toEqual(["Ada"]);
  });

  test("reads a basket delete and a restore", () => {
    const deleting = readTrashPreview(
      approval("trash", {
        action: "delete",
        by: "path",
        files: 48,
        folders: 6,
        items: [
          {
            kind: "folder",
            name: "Old drafts",
            original_path: "/Work/Old drafts",
            file_id: null,
            file_count: 48,
          },
        ],
      }),
    );
    expect(deleting.action).toBe("delete");
    if (deleting.action === "delete") {
      expect(deleting.files).toBe(48);
      expect(deleting.items[0]).toMatchObject({ kind: "folder", name: "Old drafts", fileCount: 48 });
    }
    const restoring = readTrashPreview(
      approval(
        "trash",
        {
          action: "restore",
          ref: "F7",
          kind: "folder",
          name: "Trip",
          original_path: "/Photos/Trip",
          restored_path: "/Photos/Trip",
          renamed: false,
          renamed_files: 2,
        },
        { action: "restore", id: "F7" },
      ),
    );
    expect(restoring).toMatchObject({ action: "restore", ref: "F7", renamedFiles: 2 });
  });
});

describe("readDownloadPreview", () => {
  test("reads the url_download preview", () => {
    const preview = readDownloadPreview(
      approval(
        "download_url",
        {
          tool: "download_url",
          mode: "url_download",
          url: "https://example.org/a.pdf",
          host: "example.org",
          folder_path: "/Downloads",
          file_name: "a.pdf",
          target_path: "/Downloads/a.pdf",
          name_from_server: true,
          max_bytes: 1073741824,
        },
        { url: "https://example.org/a.pdf" },
      ),
    );
    expect(preview).toEqual({
      url: "https://example.org/a.pdf",
      host: "example.org",
      fileName: "a.pdf",
      targetPath: "/Downloads/a.pdf",
      nameFromServer: true,
      maxBytes: 1073741824,
    });
  });

  test("falls back to the arguments", () => {
    const preview = readDownloadPreview(
      approval("download_url", {}, { url: "https://example.org/x", file_name: "x.bin" }),
    );
    expect(preview.url).toBe("https://example.org/x");
    expect(preview.fileName).toBe("x.bin");
    expect(preview.nameFromServer).toBe(false);
    expect(preview.maxBytes).toBeNull();
  });
});
