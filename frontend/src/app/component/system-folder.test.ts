// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";

import { translate } from "../i18n/translate";
import {
  folderDisplayName,
  isSystemFolder,
  isSystemRootPath,
  localizeSystemPath,
  systemFolderRank,
  systemRootLabel,
} from "./system-folder";

const en = (key: Parameters<typeof translate>[1]) => translate("en", key);
const zhTW = (key: Parameters<typeof translate>[1]) => translate("zh-TW", key);
const zhCN = (key: Parameters<typeof translate>[1]) => translate("zh-CN", key);

describe("system folder labels", () => {
  test("a folder with a role shows the reader's label, others keep their name", () => {
    const chat = { name: "Chat uploads", system_role: "chat_upload" as const };
    const plain = { name: "Taxes", system_role: null };
    expect(folderDisplayName(chat, en)).toBe("Chat uploads");
    expect(folderDisplayName(chat, zhTW)).toBe("聊天上傳");
    expect(folderDisplayName(chat, zhCN)).toBe("聊天上传");
    expect(folderDisplayName({ name: "Downloads", system_role: "downloads" }, zhTW)).toBe("下載");
    expect(folderDisplayName({ name: "Downloads", system_role: "downloads" }, zhCN)).toBe("下载");
    expect(folderDisplayName(plain, zhTW)).toBe("Taxes");
  });

  test("ranks roles in pinned order", () => {
    expect(systemFolderRank({ system_role: "chat_upload" })).toBe(0);
    expect(systemFolderRank({ system_role: "downloads" })).toBe(1);
    expect(systemFolderRank({ system_role: null })).toBe(2);
    expect(systemFolderRank({})).toBe(2);
    expect(isSystemFolder({ system_role: "downloads" })).toBe(true);
    expect(isSystemFolder({ system_role: null })).toBe(false);
  });

  test("localizes only a canonical leading segment of a path", () => {
    expect(localizeSystemPath("/Chat uploads/a.png", zhTW)).toBe("/聊天上傳/a.png");
    expect(localizeSystemPath("/Downloads", zhCN)).toBe("/下载");
    expect(localizeSystemPath("/Downloads2/x", zhTW)).toBe("/Downloads2/x");
    expect(localizeSystemPath("/docs/Downloads", zhTW)).toBe("/docs/Downloads");
    expect(systemRootLabel("/Downloads", zhTW)).toBe("下載");
    expect(systemRootLabel("/Downloads/x", zhTW)).toBeNull();
    expect(isSystemRootPath("/Chat uploads")).toBe(true);
    expect(isSystemRootPath("/a/Chat uploads")).toBe(false);
  });
});
