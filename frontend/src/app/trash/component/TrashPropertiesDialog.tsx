import { Link } from "react-router-dom";

import { Button } from "../../component/Button";
import { ConfirmDialog } from "../../component/ConfirmDialog";
import { Icon } from "../../component/Icon";
import { localizeSystemPath } from "../../component/system-folder";
import { useI18n } from "../../i18n";
import { rowItemType, type TrashTableRow } from "../table-rows";

/** The words for an item type: "PDF document", "Folder", "{EXT} file"… */
export function useItemTypeLabel(): (row: TrashTableRow) => string {
  const { t } = useI18n();
  return (row) => {
    const type = rowItemType(row);
    return type.id === "generic"
      ? t("trash.type.generic", { ext: type.ext })
      : t(`trash.type.${type.id}`);
  };
}

/**
 * What the basket knows about one item: name, where it was, size, type, when
 * it changed and was set aside, and who did it. It never shows file content.
 */
export function TrashPropertiesDialog({
  row,
  onClose,
}: {
  readonly row: TrashTableRow;
  readonly onClose: () => void;
}) {
  const { t, tp, formatBytes, formatNumber, formatDateTime } = useI18n();
  const typeLabel = useItemTypeLabel();
  const { entry } = row;
  const folder = row.kind === "folder";
  const byAgent = entry.deleted_by === "agent";
  const exact =
    !folder && row.sizeBytes >= 1024
      ? t("trash.props.bytes", { count: formatNumber(row.sizeBytes) })
      : null;

  return (
    <ConfirmDialog
      eyebrow={t("trash.props.eyebrow")}
      title={row.name}
      onClose={onClose}
      actions={
        <Button variant="secondary" size="sm" onClick={onClose} data-autofocus>
          {t("trash.props.close")}
        </Button>
      }
    >
      <div className="trash-props-head">
        <span className="trash-props-head__tile" aria-hidden="true">
          <Icon name={folder ? "folder" : "file"} size={22} />
        </span>
        <span className="trash-props-head__name">{row.name}</span>
      </div>
      <dl className="trash-props-list">
        <dt>{t("trash.props.type")}</dt>
        <dd>{typeLabel(row)}</dd>
        <dt>{t("trash.props.location")}</dt>
        <dd>
          <code className="trash-props-path">{localizeSystemPath(row.location, t)}</code>
        </dd>
        <dt>{t("trash.props.size")}</dt>
        <dd>
          {formatBytes(row.sizeBytes)}
          {exact ? <span className="trash-muted"> ({exact})</span> : null}
        </dd>
        {folder ? (
          <>
            <dt>{t("trash.props.contains")}</dt>
            <dd>
              {[
                tp("trash.row.files", entry.file_count),
                ...(entry.folder_count > 0 ? [tp("trash.row.folders", entry.folder_count)] : []),
              ].join(", ")}
            </dd>
          </>
        ) : null}
        <dt>{t("trash.props.modified")}</dt>
        <dd>{row.modifiedAt ? formatDateTime(row.modifiedAt) : t("trash.table.noDate")}</dd>
        <dt>{t("trash.props.deleted")}</dt>
        <dd>{formatDateTime(row.deletedAt)}</dd>
        <dt>{t("trash.props.deletedBy")}</dt>
        <dd>
          {byAgent ? t("trash.props.byLibrarian") : t("trash.props.byYou")}
          {byAgent && entry.conversation_id ? (
            <>
              {" · "}
              <Link
                to={`/chat/${entry.conversation_id}`}
                className="trash-props-link"
                onClick={onClose}
              >
                {entry.conversation_title ?? t("trash.props.openConversation")}
                <Icon name="arrow-up-right" size={12} />
              </Link>
            </>
          ) : null}
        </dd>
      </dl>
    </ConfirmDialog>
  );
}
