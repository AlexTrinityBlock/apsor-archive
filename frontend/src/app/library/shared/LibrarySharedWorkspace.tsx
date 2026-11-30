import { useCallback, useMemo, useState, type KeyboardEvent, type MouseEvent } from "react";
import { useLocation, useNavigate } from "react-router-dom";

import type { UseQueryResult } from "@tanstack/react-query";

import type {
  SharedDirectorySchema,
  SharedFileSchema,
  SharedItemListSchema,
  SharedItemSchema,
  SharedListingSchema,
} from "../../generated-apis-types/schemas";
import {
  getDownloadSharedFileUrl,
  getDownloadSharedFolderUrl,
  useListSharedWithMe,
  useReadSharedPath,
} from "../../generated-apis-types/shares/shares";
import {
  libraryFolderUrl,
  librarySharedUrl,
  type LibrarySharedRoute,
} from "../../../lib/library-url";
import { formatBytes } from "../../../lib/format";
import { useAuth } from "../../auth/AuthProvider";
import { ContextMenu, type ContextMenuItem } from "../../component/ContextMenu";
import {
  isContextMenuKey,
  openContextMenu,
  type OpenedContextMenu,
} from "../../component/context-menu";
import { Icon } from "../../component/Icon";
import { QueryState } from "../../component/QueryState";
import { useToast } from "../../component/Toast";
import { useI18n } from "../../i18n";
import { libraryTabId } from "../component/LibraryTabStrip";
import { LibrarySharedToolbar } from "../component/LibraryToolbar";
import { setLibraryClipboard, type ClipboardItem } from "../component/library-clipboard";
import { contextMenuTriggerFromKeyboard } from "../component/library-utils";
import { accountLabel } from "../component/user-search";
import "./shared.css";

type SharedTarget =
  | { readonly kind: "item"; readonly item: SharedItemSchema }
  | { readonly kind: "folder"; readonly shareId: number; readonly folder: SharedDirectorySchema }
  | { readonly kind: "file"; readonly shareId: number; readonly file: SharedFileSchema };

type SharedIndexQuery = UseQueryResult<SharedItemListSchema, unknown>;
type SharedBrowserQuery = UseQueryResult<SharedListingSchema, unknown>;

/** Start a browser download from a same-origin URL without leaving the SPA. */
function startDownload(url: string, fileName?: string): void {
  const anchor = document.createElement("a");
  anchor.href = url;
  if (fileName) {
    anchor.download = fileName;
  }
  anchor.rel = "noopener";
  document.body.append(anchor);
  anchor.click();
  anchor.remove();
}

/** Normalize the `?path=` value to a recipient-relative folder path. */
function relativePath(raw: string | null): string {
  if (!raw || raw === "/") {
    return "/";
  }
  const segments = raw.split("/").filter(Boolean);
  return segments.length === 0 ? "/" : `/${segments.join("/")}`;
}

/**
 * The Library's Shared with me collection. Items other accounts shared are
 * read-only: they can be browsed, downloaded (a folder as a ZIP), and copied
 * into this account's own archive through the in-app clipboard. They never
 * enter search, the timeline, or the agent's retrieval.
 */
export function LibrarySharedWorkspace({ route }: { readonly route: LibrarySharedRoute }) {
  const { t } = useI18n();
  const navigate = useNavigate();
  const location = useLocation();
  const shareId = route.kind === "share" ? route.shareId : null;
  const path = relativePath(new URLSearchParams(location.search).get("path"));

  // Both listings are read here, not inside the canvas, so the header's
  // breadcrumb and status line have their data without a second header.
  const index = useListSharedWithMe({ query: { enabled: shareId === null } });
  const listing = useReadSharedPath(
    shareId ?? 0,
    { path },
    { query: { enabled: shareId !== null } },
  );

  let folderCount: number;
  let fileCount: number;
  let loading: boolean;
  if (shareId === null) {
    const items = index.data?.items ?? [];
    fileCount = items.filter((item) => item.item_kind === "file").length;
    folderCount = items.length - fileCount;
    loading = index.isLoading;
  } else {
    folderCount = listing.data?.directories.length ?? 0;
    fileCount = listing.data?.files.length ?? 0;
    loading = listing.isLoading;
  }

  return (
    <div className="library-page">
      <h1 className="visually-hidden">{t("library.page.title")}</h1>
      <LibrarySharedToolbar
        lead={
          <SharedBreadcrumbs
            shareId={shareId}
            shareName={listing.data?.name ?? null}
            path={path}
          />
        }
        folderCount={folderCount}
        fileCount={fileCount}
        loading={loading}
        onOpenFiles={() => navigate(libraryFolderUrl("/"))}
        onOpenSharedIndex={() => {
          if (shareId !== null) {
            navigate(librarySharedUrl());
          }
        }}
      />
      <div
        className="library-canvas"
        id="library-panel"
        role="tabpanel"
        aria-labelledby={libraryTabId("shared")}
      >
        {shareId === null ? (
          <SharedIndex query={index} />
        ) : (
          <SharedBrowser key={shareId} shareId={shareId} query={listing} />
        )}
      </div>
    </div>
  );
}

/** The Shared with me breadcrumb, built from the Files breadcrumb's classes. */
function SharedBreadcrumbs({
  shareId,
  shareName,
  path,
}: {
  readonly shareId: number | null;
  readonly shareName: string | null;
  readonly path: string;
}) {
  const { t } = useI18n();
  const navigate = useNavigate();
  const segments = path.split("/").filter(Boolean);
  const trail: { readonly key: string; readonly label: string; readonly to: string }[] = [];
  if (shareId !== null) {
    trail.push({ key: "share", label: shareName ?? "…", to: librarySharedUrl(shareId) });
    segments.forEach((segment, index) => {
      const target = `/${segments.slice(0, index + 1).join("/")}`;
      trail.push({ key: target, label: segment, to: librarySharedUrl(shareId, target) });
    });
  }
  const rootLabel = (
    <>
      <Icon name="users" size={15} />
      <span>{t("library.shared.title")}</span>
    </>
  );

  return (
    <nav className="library-crumbs" aria-label={t("library.shared.breadcrumbs")}>
      <ol>
        <li>
          {trail.length === 0 ? (
            <span className="library-crumb library-crumb--root is-current" aria-current="page">
              {rootLabel}
            </span>
          ) : (
            <button
              type="button"
              className="library-crumb library-crumb--root"
              onClick={() => navigate(librarySharedUrl())}
            >
              {rootLabel}
            </button>
          )}
        </li>
        {trail.map((crumb, index) => (
          <li key={crumb.key}>
            <span className="library-crumbs__sep" aria-hidden="true">
              <Icon name="chevron-right" size={11} />
            </span>
            {index === trail.length - 1 ? (
              <span className="library-crumb is-current" aria-current="page">
                {crumb.label}
              </span>
            ) : (
              <button
                type="button"
                className="library-crumb"
                onClick={() => navigate(crumb.to)}
              >
                {crumb.label}
              </button>
            )}
          </li>
        ))}
      </ol>
    </nav>
  );
}

function useSharedMenu() {
  const { t } = useI18n();
  const toast = useToast();
  const navigate = useNavigate();
  const { user } = useAuth();
  const [menu, setMenu] = useState<OpenedContextMenu<SharedTarget> | null>(null);

  const copyToClipboard = useCallback(
    (entry: ClipboardItem) => {
      if (!user) {
        return;
      }
      setLibraryClipboard(user.user_id, [entry]);
      toast.success(t("library.clipboard.copiedToast", { name: entry.name }));
    },
    [t, toast, user],
  );

  const items = useMemo<readonly ContextMenuItem[]>(() => {
    if (!menu) {
      return [];
    }
    const target = menu.target;
    if (target.kind === "item") {
      const item = target.item;
      const isFile = item.item_kind === "file" && item.file !== null;
      const result: ContextMenuItem[] = [];
      if (!isFile) {
        result.push({
          id: "open",
          label: t("library.contextMenu.openFolder"),
          icon: "folder",
          onSelect: () => navigate(librarySharedUrl(item.share_id)),
        });
      }
      result.push(
        {
          id: "download",
          label: t("library.contextMenu.download"),
          icon: "arrow-down",
          disabled: isFile && !item.file?.has_original,
          onSelect: () =>
            isFile && item.file
              ? startDownload(
                  getDownloadSharedFileUrl(item.share_id, item.file.file_id),
                  item.file.file_name,
                )
              : startDownload(getDownloadSharedFolderUrl(item.share_id, { path: "/" })),
        },
        {
          id: "copy",
          label: t("library.contextMenu.copyItem"),
          icon: "copy",
          disabled: isFile && !item.file?.has_original,
          onSelect: () =>
            copyToClipboard(
              isFile && item.file
                ? {
                    source: "shared",
                    kind: "file",
                    shareId: item.share_id,
                    fileId: item.file.file_id,
                    name: item.file.file_name,
                  }
                : {
                    source: "shared",
                    kind: "folder",
                    shareId: item.share_id,
                    path: "/",
                    name: item.name,
                  },
            ),
        },
      );
      return result;
    }
    if (target.kind === "folder") {
      const { shareId, folder } = target;
      return [
        {
          id: "open",
          label: t("library.contextMenu.openFolder"),
          icon: "folder",
          onSelect: () => navigate(librarySharedUrl(shareId, folder.path)),
        },
        {
          id: "download",
          label: t("library.contextMenu.download"),
          icon: "arrow-down",
          onSelect: () =>
            startDownload(getDownloadSharedFolderUrl(shareId, { path: folder.path })),
        },
        {
          id: "copy",
          label: t("library.contextMenu.copyItem"),
          icon: "copy",
          onSelect: () =>
            copyToClipboard({
              source: "shared",
              kind: "folder",
              shareId,
              path: folder.path,
              name: folder.name,
            }),
        },
      ];
    }
    const { shareId, file } = target;
    return [
      {
        id: "download",
        label: t("library.contextMenu.download"),
        icon: "arrow-down",
        disabled: !file.has_original,
        onSelect: () =>
          startDownload(getDownloadSharedFileUrl(shareId, file.file_id), file.file_name),
      },
      {
        id: "copy",
        label: t("library.contextMenu.copyItem"),
        icon: "copy",
        disabled: !file.has_original,
        onSelect: () =>
          copyToClipboard({
            source: "shared",
            kind: "file",
            shareId,
            fileId: file.file_id,
            name: file.file_name,
          }),
      },
    ];
  }, [copyToClipboard, menu, navigate, t]);

  const open = useCallback(
    (event: MouseEvent<HTMLElement>, target: SharedTarget) =>
      setMenu(openContextMenu(event, target)),
    [],
  );
  const openFromKey = useCallback(
    (event: KeyboardEvent<HTMLElement>, target: SharedTarget) => {
      if (!isContextMenuKey(event)) {
        return;
      }
      event.preventDefault();
      setMenu(openContextMenu(contextMenuTriggerFromKeyboard(event.currentTarget), target));
    },
    [],
  );

  const element = menu ? (
    <ContextMenu
      x={menu.x}
      y={menu.y}
      items={items}
      label={t("library.contextMenu.label")}
      onClose={() => setMenu(null)}
      returnFocus={menu.returnFocus instanceof HTMLElement ? menu.returnFocus : null}
    />
  ) : null;

  return { open, openFromKey, element };
}

function SharedIndex({ query: shared }: { readonly query: SharedIndexQuery }) {
  const { t, formatDate } = useI18n();
  const navigate = useNavigate();
  const menu = useSharedMenu();
  const items = shared.data?.items ?? [];

  const activate = (item: SharedItemSchema) => {
    if (item.item_kind === "file" && item.file) {
      if (item.file.has_original) {
        startDownload(getDownloadSharedFileUrl(item.share_id, item.file.file_id), item.file.file_name);
      }
      return;
    }
    navigate(librarySharedUrl(item.share_id));
  };

  return (
    <section className="library-shared" aria-labelledby="library-shared-title">
      <header className="library-shared__head">
        <h2 id="library-shared-title" className="visually-hidden">
          {t("library.shared.title")}
        </h2>
        <p className="library-shared__note">{t("library.shared.note")}</p>
      </header>
      <QueryState
        loading={shared.isLoading}
        error={shared.error}
        loadingLabel={t("library.shared.loading")}
      >
        {items.length === 0 ? (
          <p className="library-shared__empty">{t("library.shared.empty")}</p>
        ) : (
          <ul className="library-shared__list">
            {items.map((item) => (
              <li key={item.share_id}>
                <button
                  type="button"
                  className="library-shared__row"
                  onClick={() => activate(item)}
                  onContextMenu={(event) => menu.open(event, { kind: "item", item })}
                  onKeyDown={(event) => menu.openFromKey(event, { kind: "item", item })}
                  aria-label={t(
                    item.item_kind === "file"
                      ? "library.shared.fileAria"
                      : "library.shared.folderAria",
                    { name: item.name, owner: accountLabel(item.owner) },
                  )}
                >
                  <Icon name={item.item_kind === "file" ? "file" : "folder"} size={18} />
                  <span className="library-shared__name">{item.name}</span>
                  <span className="library-shared__meta">
                    {t("library.shared.from", { owner: accountLabel(item.owner) })}
                  </span>
                  <span className="library-shared__meta">
                    {item.file ? formatBytes(item.file.size_bytes) : t("library.shared.folder")}
                  </span>
                  <span className="library-shared__meta">{formatDate(item.shared_at)}</span>
                </button>
              </li>
            ))}
          </ul>
        )}
      </QueryState>
      {menu.element}
    </section>
  );
}

function SharedBrowser({
  shareId,
  query: listing,
}: {
  readonly shareId: number;
  readonly query: SharedBrowserQuery;
}) {
  const { t, formatDate } = useI18n();
  const navigate = useNavigate();
  const menu = useSharedMenu();
  const data = listing.data;

  return (
    <section className="library-shared" aria-labelledby="library-shared-title">
      <header className="library-shared__head">
        <h2 id="library-shared-title" className="visually-hidden">
          {data?.name ?? t("library.shared.title")}
        </h2>
        {data ? (
          <p className="library-shared__note">
            {t("library.shared.sharedBy", { owner: accountLabel(data.owner) })}
          </p>
        ) : null}
      </header>
      <QueryState
        loading={listing.isLoading}
        error={listing.error}
        loadingLabel={t("library.shared.loading")}
      >
        {data && data.directories.length + data.files.length === 0 ? (
          <p className="library-shared__empty">{t("library.shared.emptyFolder")}</p>
        ) : (
          <ul className="library-shared__list">
            {data?.directories.map((folder) => (
              <li key={folder.path}>
                <button
                  type="button"
                  className="library-shared__row"
                  onClick={() => navigate(librarySharedUrl(shareId, folder.path))}
                  onContextMenu={(event) => menu.open(event, { kind: "folder", shareId, folder })}
                  onKeyDown={(event) => menu.openFromKey(event, { kind: "folder", shareId, folder })}
                >
                  <Icon name="folder" size={18} />
                  <span className="library-shared__name">{folder.name}</span>
                  <span className="library-shared__meta">{t("library.shared.folder")}</span>
                </button>
              </li>
            ))}
            {data?.files.map((file) => (
              <li key={file.file_id}>
                <button
                  type="button"
                  className="library-shared__row"
                  disabled={!file.has_original}
                  onClick={() =>
                    startDownload(getDownloadSharedFileUrl(shareId, file.file_id), file.file_name)
                  }
                  onContextMenu={(event) => menu.open(event, { kind: "file", shareId, file })}
                  onKeyDown={(event) => menu.openFromKey(event, { kind: "file", shareId, file })}
                  aria-label={t("library.shared.downloadAria", { name: file.file_name })}
                >
                  <Icon name="file" size={18} />
                  <span className="library-shared__name">{file.file_name}</span>
                  <span className="library-shared__meta">{formatBytes(file.size_bytes)}</span>
                  <span className="library-shared__meta">{formatDate(file.update_time)}</span>
                </button>
              </li>
            ))}
          </ul>
        )}
      </QueryState>
      {menu.element}
    </section>
  );
}
