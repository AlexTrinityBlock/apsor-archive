import { Icon } from "../../../component/Icon";
import { useI18n } from "../../../i18n";
import { formatBytes } from "../../../../lib/format";
import { libraryFileUrl } from "../../../../lib/library-url";
import { fileRefText } from "../../../chat/file-ref";
import { textEditLocatedText } from "../../text-edit-error";
import { recordId, textField } from "../../trace";
import {
  InspectorFileStage,
  LivePanel,
  PanelEmpty,
  PanelLink,
  PanelMeta,
  type PanelProps,
} from "./common";
import { ToolErrorPanel } from "./ErrorPanel";

/** How much of each argument the panel prints; the full text stays in the trace. */
const ARGUMENT_PREVIEW_CHARS = 4_000;

function preview(value: string | null): string | null {
  if (value === null) {
    return null;
  }
  return value.length > ARGUMENT_PREVIEW_CHARS
    ? `${value.slice(0, ARGUMENT_PREVIEW_CHARS)}…`
    : value;
}

function ChangeBlock({ label, value }: { readonly label: string; readonly value: string | null }) {
  if (value === null) {
    return null;
  }
  return (
    <div className="pi-text-edit__change">
      <p className="eyebrow">{label}</p>
      <pre className="viewer-pre is-wrapped">{preview(value)}</pre>
    </div>
  );
}

/** `text_edit`: what was replaced, the new version, and the file itself. */
export function TextEditPanel({ item }: PanelProps) {
  const { t, formatNumber } = useI18n();
  const data = item.data;
  const path = textField(data, "path") ?? textField(item.arguments, "path");
  const oldStr = textField(item.arguments, "old_str");
  const newStr = textField(item.arguments, "new_str");

  if (item.live || item.status.toLowerCase() === "running") {
    return <LivePanel item={item} detail={t("chat.panels.textEdit.liveDetail")} />;
  }
  if (item.status.toLowerCase() === "error") {
    const current = textEditLocatedText(data);
    return (
      <div className="pi-text-edit">
        <ToolErrorPanel item={item} />
        <ChangeBlock label={t("chat.panels.textEdit.currentText")} value={current} />
        <ChangeBlock label={t("chat.panels.textEdit.oldStr")} value={oldStr || null} />
      </div>
    );
  }

  // The result names the new version; a call that named its file by id
  // (archive-tools-v38) still names it while the result is missing one.
  const fileId = recordId(data, "file_id") ?? recordId(item.arguments, "file_id");
  const created = textField(data, "action") === "created";
  const indexing = textField(data, "status") === "indexing";
  const size = typeof data?.size_bytes === "number" ? data.size_bytes : null;
  const version = typeof data?.version === "number" ? data.version : null;

  return (
    <div className="pi-presentation pi-text-edit">
      <header className="pi-presentation__head">
        <span className="pi-presentation__mark" aria-hidden="true">
          <Icon name="file" size={18} />
        </span>
        <div>
          <p className="eyebrow">
            {created ? t("chat.panels.textEdit.created") : t("chat.panels.textEdit.edited")}
          </p>
          <strong>
            {fileId !== null ? <code>{fileRefText(fileId)}</code> : null}
            {fileId !== null && path ? " " : null}
            {path ?? (fileId === null ? t("chat.panels.common.toolFallback") : null)}
          </strong>
        </div>
        {fileId !== null ? (
          <PanelLink to={libraryFileUrl(fileId, "files")}>
            {t("chat.panels.common.openInLibrary")}
          </PanelLink>
        ) : null}
      </header>
      <dl className="pi-panel-meta">
        {size !== null ? (
          <PanelMeta label={t("chat.panels.textEdit.size")} value={formatBytes(size)} />
        ) : null}
        {version !== null ? (
          <PanelMeta
            label={t("chat.panels.textEdit.version")}
            value={formatNumber(version)}
          />
        ) : null}
      </dl>
      {created ? null : (
        <>
          <ChangeBlock label={t("chat.panels.textEdit.oldStr")} value={oldStr} />
          <ChangeBlock label={t("chat.panels.textEdit.newStr")} value={newStr} />
        </>
      )}
      {indexing || fileId === null ? (
        <PanelEmpty
          icon="info"
          title={t("chat.panels.textEdit.indexingTitle")}
          detail={t("chat.panels.textEdit.indexingDetail")}
        />
      ) : (
        <div className="pi-presentation__stage">
          <InspectorFileStage fileId={fileId} />
        </div>
      )}
    </div>
  );
}
