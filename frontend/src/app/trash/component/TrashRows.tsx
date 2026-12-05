import { useState, type ReactNode } from "react";
import { Link, useNavigate } from "react-router-dom";

import { Button } from "../../component/Button";
import { ContextMenu, type ContextMenuItem } from "../../component/ContextMenu";
import { Icon } from "../../component/Icon";
import type {
  TrashEntrySchema,
  TrashInsideFileSchema,
  TrashInsideFolderSchema,
  TrashLocationSchema,
} from "../../generated-apis-types/schemas";
import { useI18n } from "../../i18n";
import { formatBytes } from "../../../lib/format";
import { highlightTerms } from "../../../lib/highlight";
import { libraryFileUrl } from "../../../lib/library-url";
import {
  middleTruncatePath,
  trashEntryUrl,
  trashUrl,
} from "../trash-rules";
import { DeleteForeverDialog } from "./DeleteForeverDialog";

/** Highlight the matched part of a name while a search is active. */
function Name({ name, query }: { readonly name: string; readonly query?: string }) {
  return <>{query ? highlightTerms(name, query) : name}</>;
}

function useCountLabel() {
  const { t, formatNumber } = useI18n();
  return {
    files: (count: number) =>
      t(count === 1 ? "trash.row.filesOne" : "trash.row.filesOther", {
        count: formatNumber(count),
      }),
    folders: (count: number) =>
      t(count === 1 ? "trash.row.foldersOne" : "trash.row.foldersOther", {
        count: formatNumber(count),
      }),
  };
}

/** A virtual row: an original folder that holds basket entries below it. */
export function TrashLocationRow({ location }: { readonly location: TrashLocationSchema }) {
  const { t, formatNumber } = useI18n();
  const count = formatNumber(location.entry_count);
  return (
    <li className="trash-row trash-row--location">
      <Link
        to={trashUrl({ view: "location", location: location.path })}
        className="trash-row__link"
        aria-label={t("trash.location.open", { name: location.name, count })}
      >
        <span className="trash-row__mark trash-row__mark--location" aria-hidden="true">
          <Icon name="folder" size={18} />
        </span>
        <span className="trash-row__name">{location.name}</span>
        <span className="trash-row__meta">
          {t(
            location.entry_count === 1
              ? "trash.location.countOne"
              : "trash.location.countOther",
            { count },
          )}
        </span>
        <Icon name="chevron-right" size={16} className="trash-row__chevron" />
      </Link>
    </li>
  );
}

/** "Deleted 2 hours ago · by your librarian in “Sorting summer” ↗". */
function DeletedLine({ entry }: { readonly entry: TrashEntrySchema }) {
  const { t, formatRelative, formatDateTime } = useI18n();
  const byAgent = entry.deleted_by === "agent";
  let by: string;
  if (!byAgent) {
    by = t("trash.row.byYou");
  } else if (entry.conversation_title) {
    by = t("trash.row.byLibrarianIn", { conversation: entry.conversation_title });
  } else {
    by = t("trash.row.byLibrarian");
  }
  return (
    <span className="trash-row__deleted">
      <time dateTime={entry.deleted_at} title={formatDateTime(entry.deleted_at)}>
        {t("trash.row.deleted", { time: formatRelative(entry.deleted_at) })}
      </time>
      <span aria-hidden="true"> · </span>
      <span className={byAgent ? "trash-row__by is-agent" : "trash-row__by"}>
        <span className="trash-row__by-full">{by}</span>
        <span className="trash-row__by-short">
          {byAgent ? t("trash.row.byLibrarian") : t("trash.row.byYou")}
        </span>
      </span>
      {byAgent && entry.conversation_id ? (
        <Link
          to={`/chat/${entry.conversation_id}`}
          className="trash-row__conversation"
          aria-label={t("trash.row.openConversation")}
          title={t("trash.row.openConversation")}
        >
          <Icon name="arrow-up-right" size={12} />
        </Link>
      ) : null}
    </span>
  );
}

function RestoreButton({
  label,
  name,
  pending,
  onRestore,
}: {
  readonly label: string;
  readonly name: string;
  readonly pending: boolean;
  readonly onRestore: () => void;
}) {
  const { t } = useI18n();
  return (
    <Button
      variant="secondary"
      size="sm"
      className="trash-row__restore"
      onClick={onRestore}
      disabled={pending}
      aria-label={t("trash.row.restoreNamed", { name })}
      title={t("trash.row.restoreNamed", { name })}
    >
      <Icon name="history" size={14} />
      <span className="trash-row__action-label">
        {pending ? t("trash.row.restoring") : label}
      </span>
    </Button>
  );
}

function RowError({
  message,
  onRetry,
}: {
  readonly message: string | undefined;
  readonly onRetry: () => void;
}) {
  const { t } = useI18n();
  if (!message) {
    return null;
  }
  return (
    <p className="trash-row__error" role="alert">
      <Icon name="info" size={13} />
      <span>{message}</span>
      <button type="button" className="trash-text-button" onClick={onRetry}>
        {t("trash.row.tryAgain")}
      </button>
    </p>
  );
}

interface TrashEntryRowProps {
  readonly entry: TrashEntrySchema;
  /** Newest-first and search views name the original location on the row. */
  readonly showLocation?: boolean;
  readonly query?: string;
  readonly highlighted?: boolean;
  readonly hero?: boolean;
  readonly pending: boolean;
  readonly error?: string;
  readonly onRestore: () => void;
  readonly onDeleted?: () => void;
}

/** One real basket entry: a deleted file, or a deleted folder as one item. */
export function TrashEntryRow({
  entry,
  showLocation = false,
  query,
  highlighted = false,
  hero = false,
  pending,
  error,
  onRestore,
  onDeleted,
}: TrashEntryRowProps) {
  const { t, formatDateTime } = useI18n();
  const counts = useCountLabel();
  const navigate = useNavigate();
  const [menuAt, setMenuAt] = useState<{
    x: number;
    y: number;
    trigger: HTMLElement;
  } | null>(null);
  const [confirming, setConfirming] = useState(false);
  const folder = entry.kind === "folder";

  const items: ContextMenuItem[] = [];
  if (showLocation) {
    items.push({
      id: "show-location",
      label: t("trash.row.showLocation"),
      icon: "folder",
      onSelect: () =>
        navigate(
          trashUrl({ view: "location", location: entry.original_parent, focus: entry.id }),
        ),
    });
  }
  items.push({
    id: "delete-forever",
    label: t("trash.row.deleteForever"),
    icon: "trash",
    danger: true,
    onSelect: () => setConfirming(true),
  });

  const metaParts: ReactNode[] = folder
    ? [
        hero ? t("trash.entry.deletedFolder") : t("trash.row.folder"),
        counts.files(entry.file_count),
        ...(hero && entry.folder_count > 0 ? [counts.folders(entry.folder_count)] : []),
        formatBytes(entry.size_bytes),
      ]
    : [formatBytes(entry.size_bytes)];

  let target: string | null = null;
  if (!hero && folder) {
    target = trashEntryUrl(entry.id);
  } else if (!hero && entry.file_id) {
    target = libraryFileUrl(entry.file_id);
  }
  const by = entry.deleted_by === "agent" ? t("trash.row.byLibrarian") : t("trash.row.byYou");
  const body = (
    <>
      <span className="trash-row__mark" aria-hidden="true">
        <Icon name={folder ? "folder" : "file"} size={hero ? 22 : 18} />
      </span>
      <span className="trash-row__name">
        <Name name={entry.name} query={query} />
      </span>
      <span className="trash-row__meta">
        {metaParts.map((part, index) => (
          <span key={index}>{part}</span>
        ))}
      </span>
      {showLocation || hero ? (
        <span className="trash-row__location" title={entry.original_path}>
          {hero
            ? t("trash.row.wasAt", { path: entry.original_path })
            : middleTruncatePath(entry.original_parent)}
        </span>
      ) : null}
    </>
  );

  return (
    <li
      id={`trash-entry-${entry.id}`}
      className={[
        "trash-row",
        hero ? "trash-row--hero" : null,
        highlighted ? "is-highlighted" : null,
      ]
        .filter(Boolean)
        .join(" ")}
    >
      <div className="trash-row__main">
        {target ? (
          <Link
            to={target}
            className="trash-row__link"
            aria-label={t("trash.row.openLabel", {
              name: entry.name,
              time: formatDateTime(entry.deleted_at),
              by,
            })}
          >
            {body}
          </Link>
        ) : (
          <div className="trash-row__link is-static">{body}</div>
        )}
        <DeletedLine entry={entry} />
        <RowError message={error} onRetry={onRestore} />
      </div>
      <div className="trash-row__actions">
        <RestoreButton
          label={
            hero ? t("trash.row.restoreFolder") : t("trash.row.restore")
          }
          name={entry.name}
          pending={pending}
          onRestore={onRestore}
        />
        <button
          type="button"
          className="trash-icon-button"
          aria-label={t("trash.row.more", { name: entry.name })}
          aria-haspopup="menu"
          aria-expanded={menuAt !== null}
          onClick={(event) => {
            const trigger = event.currentTarget;
            const rect = trigger.getBoundingClientRect();
            setMenuAt({ x: rect.right, y: rect.bottom, trigger });
          }}
        >
          <Icon name="more" size={16} />
        </button>
      </div>
      {menuAt ? (
        <ContextMenu
          x={menuAt.x}
          y={menuAt.y}
          items={items}
          label={t("trash.row.menuLabel", { name: entry.name })}
          onClose={() => setMenuAt(null)}
          returnFocus={menuAt.trigger}
        />
      ) : null}
      {confirming ? (
        <DeleteForeverDialog
          entry={entry}
          onClose={() => setConfirming(false)}
          onDeleted={() => {
            setConfirming(false);
            onDeleted?.();
          }}
        />
      ) : null}
    </li>
  );
}

/** A subfolder inside a deleted folder entry: navigates only. */
export function TrashInsideFolderRow({
  entryId,
  folder,
  query,
  insideName,
}: {
  readonly entryId: number;
  readonly folder: TrashInsideFolderSchema | { name: string; path: string; file_count?: number };
  readonly query?: string;
  /** Search hits name the deleted folder entry they sit in. */
  readonly insideName?: string;
}) {
  const { t } = useI18n();
  const counts = useCountLabel();
  const files = folder.file_count === undefined ? null : counts.files(folder.file_count);
  return (
    <li className="trash-row trash-row--location">
      <Link
        to={trashEntryUrl(entryId, folder.path)}
        className="trash-row__link"
        aria-label={
          files ? t("trash.entry.openFolder", { name: folder.name, files }) : folder.name
        }
      >
        <span className="trash-row__mark trash-row__mark--location" aria-hidden="true">
          <Icon name="folder" size={18} />
        </span>
        <span className="trash-row__name">
          <Name name={folder.name} query={query} />
        </span>
        <span className="trash-row__meta">
          {insideName ? <span>{t("trash.row.insideEntry", { name: insideName })}</span> : null}
          {files ? <span>{files}</span> : null}
        </span>
        <Icon name="chevron-right" size={16} className="trash-row__chevron" />
      </Link>
    </li>
  );
}

/** A file inside a deleted folder entry: restore it on its own. */
export function TrashInsideFileRow({
  file,
  query,
  insideName,
  pending,
  error,
  onRestore,
}: {
  readonly file: Pick<TrashInsideFileSchema, "file_id" | "name" | "size_bytes" | "original_path">;
  readonly query?: string;
  readonly insideName?: string;
  readonly pending: boolean;
  readonly error?: string;
  readonly onRestore: () => void;
}) {
  const { t } = useI18n();
  return (
    <li className="trash-row">
      <div className="trash-row__main">
        <Link to={libraryFileUrl(file.file_id)} className="trash-row__link">
          <span className="trash-row__mark" aria-hidden="true">
            <Icon name="file" size={18} />
          </span>
          <span className="trash-row__name">
            <Name name={file.name} query={query} />
          </span>
          <span className="trash-row__meta">
            <span>{formatBytes(file.size_bytes)}</span>
          </span>
          {insideName ? (
            <span className="trash-row__location" title={file.original_path}>
              {t("trash.row.insideEntry", { name: insideName })}
            </span>
          ) : null}
        </Link>
        <RowError message={error} onRetry={onRestore} />
      </div>
      <div className="trash-row__actions">
        <RestoreButton
          label={t("trash.row.restoreFile")}
          name={file.name}
          pending={pending}
          onRestore={onRestore}
        />
      </div>
    </li>
  );
}
