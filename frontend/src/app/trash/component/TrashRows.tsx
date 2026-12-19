import { useState, type ReactNode } from "react";
import { Link } from "react-router-dom";

import { Button } from "../../component/Button";
import { ContextMenu, type ContextMenuItem } from "../../component/ContextMenu";
import { Icon } from "../../component/Icon";
import type {
  TrashEntrySchema,
  TrashInsideFileSchema,
  TrashInsideFolderSchema,
} from "../../generated-apis-types/schemas";
import { useI18n } from "../../i18n";
import { libraryFileUrl } from "../../../lib/library-url";
import { trashEntryUrl } from "../trash-rules";
import { DeleteForeverDialog } from "./DeleteForeverDialog";

function useCountLabel() {
  const { tp } = useI18n();
  return {
    files: (count: number) =>
      tp("trash.row.files", count),
    folders: (count: number) =>
      tp("trash.row.folders", count),
  };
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
  readonly pending: boolean;
  readonly error?: string;
  readonly onRestore: () => void;
  readonly onDeleted?: () => void;
}

/** The deleted folder entry as the summary band of its own page. */
export function TrashEntryRow({
  entry,
  pending,
  error,
  onRestore,
  onDeleted,
}: TrashEntryRowProps) {
  const { t, formatBytes } = useI18n();
  const counts = useCountLabel();
  const [menuAt, setMenuAt] = useState<{
    x: number;
    y: number;
    trigger: HTMLElement;
  } | null>(null);
  const [confirming, setConfirming] = useState(false);

  const items: ContextMenuItem[] = [
    {
      id: "delete-forever",
      label: t("trash.row.deleteForever"),
      icon: "trash",
      danger: true,
      onSelect: () => setConfirming(true),
    },
  ];

  const metaParts: ReactNode[] = [
    t("trash.entry.deletedFolder"),
    counts.files(entry.file_count),
    ...(entry.folder_count > 0 ? [counts.folders(entry.folder_count)] : []),
    formatBytes(entry.size_bytes),
  ];

  return (
    <li id={`trash-entry-${entry.id}`} className="trash-row trash-row--hero">
      <div className="trash-row__main">
        <div className="trash-row__link is-static">
          <span className="trash-row__mark" aria-hidden="true">
            <Icon name="folder" size={22} />
          </span>
          <span className="trash-row__name">{entry.name}</span>
          <span className="trash-row__meta">
            {metaParts.map((part, index) => (
              <span key={index}>{part}</span>
            ))}
          </span>
          <span className="trash-row__location" title={entry.original_path}>
            {t("trash.row.wasAt", { path: entry.original_path })}
          </span>
        </div>
        <DeletedLine entry={entry} />
        <RowError message={error} onRetry={onRestore} />
      </div>
      <div className="trash-row__actions">
        <RestoreButton
          label={t("trash.row.restoreFolder")}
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
}: {
  readonly entryId: number;
  readonly folder: TrashInsideFolderSchema;
}) {
  const { t } = useI18n();
  const counts = useCountLabel();
  const files = counts.files(folder.file_count);
  return (
    <li className="trash-row trash-row--location">
      <Link
        to={trashEntryUrl(entryId, folder.path)}
        className="trash-row__link"
        aria-label={t("trash.entry.openFolder", { name: folder.name, files })}
      >
        <span className="trash-row__mark trash-row__mark--location" aria-hidden="true">
          <Icon name="folder" size={18} />
        </span>
        <span className="trash-row__name">{folder.name}</span>
        <span className="trash-row__meta">
          <span>{files}</span>
        </span>
        <Icon name="chevron-right" size={16} className="trash-row__chevron" />
      </Link>
    </li>
  );
}

/** A file inside a deleted folder entry: restore it on its own. */
export function TrashInsideFileRow({
  file,
  pending,
  error,
  onRestore,
}: {
  readonly file: Pick<TrashInsideFileSchema, "file_id" | "name" | "size_bytes">;
  readonly pending: boolean;
  readonly error?: string;
  readonly onRestore: () => void;
}) {
  const { t, formatBytes } = useI18n();
  return (
    <li className="trash-row">
      <div className="trash-row__main">
        <Link to={libraryFileUrl(file.file_id)} className="trash-row__link">
          <span className="trash-row__mark" aria-hidden="true">
            <Icon name="file" size={18} />
          </span>
          <span className="trash-row__name">{file.name}</span>
          <span className="trash-row__meta">
            <span>{formatBytes(file.size_bytes)}</span>
          </span>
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
