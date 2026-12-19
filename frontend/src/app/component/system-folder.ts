import type { Translate } from "../i18n";

/** The folder roles the backend pins and locks (`folder.system_role`). */
export type SystemFolderRole = "chat_upload" | "downloads";

/** Anything that may carry a role: path listings, folder rows, move targets. */
export interface SystemFolderLike {
  readonly system_role?: SystemFolderRole | null;
}

/** Roles in their pinned order at the Library root. */
export const SYSTEM_FOLDER_ORDER: readonly SystemFolderRole[] = ["chat_upload", "downloads"];

/** The canonical stored root segment of each role (the English name). */
const CANONICAL_NAMES: Readonly<Record<SystemFolderRole, string>> = {
  chat_upload: "Chat uploads",
  downloads: "Downloads",
};

const LABEL_KEYS = {
  chat_upload: "library.systemFolder.chatUpload",
  downloads: "library.systemFolder.downloads",
} as const;

/** True for a folder that cannot be renamed, moved, or deleted. */
export function isSystemFolder(folder: SystemFolderLike | null | undefined): boolean {
  return Boolean(folder?.system_role);
}

/** 0 and 1 for the pinned roles in order, `SYSTEM_FOLDER_ORDER.length` for everything else. */
export function systemFolderRank(folder: SystemFolderLike): number {
  const index = folder.system_role ? SYSTEM_FOLDER_ORDER.indexOf(folder.system_role) : -1;
  return index === -1 ? SYSTEM_FOLDER_ORDER.length : index;
}

/** The reader-language label of a role. */
export function systemFolderLabel(role: SystemFolderRole, t: Translate): string {
  return t(LABEL_KEYS[role]);
}

/** A folder's display name: the localized role label, else its stored name. */
export function folderDisplayName(
  folder: SystemFolderLike & { readonly name: string },
  t: Translate,
): string {
  return folder.system_role ? systemFolderLabel(folder.system_role, t) : folder.name;
}

/** The localized label when `path` is exactly a system folder's root, else null. */
export function systemRootLabel(path: string, t: Translate): string | null {
  const role = SYSTEM_FOLDER_ORDER.find((candidate) => path === `/${CANONICAL_NAMES[candidate]}`);
  return role ? systemFolderLabel(role, t) : null;
}

/**
 * Best effort: replaces a leading canonical system segment of an archive path
 * with its localized label (`/Chat uploads/a.png` becomes `/聊天上傳/a.png`
 * in the Traditional Chinese locale). Other paths are returned unchanged.
 */
export function localizeSystemPath(path: string, t: Translate): string {
  for (const role of SYSTEM_FOLDER_ORDER) {
    const root = `/${CANONICAL_NAMES[role]}`;
    if (path === root || path.startsWith(`${root}/`)) {
      return `/${systemFolderLabel(role, t)}${path.slice(root.length)}`;
    }
  }
  return path;
}

/** True when `path` is the root of a system folder (`/Chat uploads`, `/Downloads`). */
export function isSystemRootPath(path: string): boolean {
  return SYSTEM_FOLDER_ORDER.some((role) => path === `/${CANONICAL_NAMES[role]}`);
}
