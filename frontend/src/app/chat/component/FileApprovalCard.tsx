import type { ReactNode } from "react";
import { Link } from "react-router-dom";

import { formatBytes } from "../../../lib/format";
import { Badge } from "../../component/Badge";
import { Button } from "../../component/Button";
import { Icon, type IconName } from "../../component/Icon";
import { useI18n } from "../../i18n";
import type { AgentApprovalSchema } from "../../generated-apis-types/schemas";
import {
  APPROVAL_VISIBLE,
  baseName,
  DIFF_MAX_LINES,
  diffLines,
  LIBRARIAN_ACCESS_LINK,
  PREVIEW_LINES,
  readMovePreview,
  readTrashPreview,
  readWritePreview,
  type TrashDeletePreview,
  type TrashRestorePreview,
} from "../file-approval";
import { AccessChange } from "./AccessChange";
import { PathList, PathText, WithSlot } from "./FilePathText";

interface FileApprovalCardProps {
  readonly approval: AgentApprovalSchema;
  readonly disabled: boolean;
  readonly archived: boolean;
  readonly onResolve: (decision: "approve" | "reject") => void;
}

interface ShellProps extends FileApprovalCardProps {
  readonly icon: IconName;
  readonly eyebrow: string;
  readonly title: string;
  readonly risk: string;
  readonly approveLabel: string;
  readonly approveIcon: IconName;
  readonly children: ReactNode;
}

/** "Creates N folders: …" (shared by write and move approvals). */
function CreatesFolders({ paths }: { readonly paths: readonly string[] }) {
  const { t, formatNumber } = useI18n();
  if (paths.length === 0) {
    return null;
  }
  const key = paths.length === 1 ? "chat.approval.files.move.createsOne" : "chat.approval.files.move.createsOther";
  return (
    <p className="chat-file-approval__line">
      <WithSlot
        text={(slot) => t(key, { count: formatNumber(paths.length), paths: slot })}
        slot={<PathList paths={paths} total={paths.length} visible={APPROVAL_VISIBLE} />}
      />
    </p>
  );
}

function useCountLabels() {
  const { t, formatNumber } = useI18n();
  return {
    files: (count: number) =>
      t(count === 1 ? "trash.row.filesOne" : "trash.row.filesOther", { count: formatNumber(count) }),
    folders: (count: number) =>
      t(count === 1 ? "trash.row.foldersOne" : "trash.row.foldersOther", {
        count: formatNumber(count),
      }),
  };
}

/**
 * The shared approval shell for a library change: header with the pending
 * badge, the proposal, a one-line risk note, Reject then Approve, a link to
 * Librarian access, and collapsed details.
 */
function FileApprovalShell({
  approval,
  disabled,
  archived,
  onResolve,
  icon,
  eyebrow,
  title,
  risk,
  approveLabel,
  approveIcon,
  children,
}: ShellProps) {
  const { t, formatRelative } = useI18n();
  const blocked = disabled || archived;
  return (
    <article
      className="chat-result chat-tool-step chat-approval chat-file-approval"
      role="group"
      aria-label={t("chat.approval.files.aria")}
    >
      <header className="chat-result__head chat-tool-step__head">
        <span className="chat-result__mark" aria-hidden="true">
          <Icon name={icon} size={15} />
        </span>
        <div className="chat-result__heading">
          <p className="eyebrow">{eyebrow}</p>
          <h3>{title}</h3>
        </div>
        <span className="chat-tool-step__badges">
          <Badge tone="ochre">{t("chat.approval.pending")}</Badge>
        </span>
      </header>
      {children}
      <p className="chat-approval__risk">
        <Icon name="info" size={14} />
        {risk}
      </p>
      {archived ? (
        <p className="chat-approval__notice" role="status">
          {t("chat.approval.archived")}
        </p>
      ) : null}
      <footer className="chat-approval__actions">
        <Button
          variant="secondary"
          size="sm"
          onClick={() => onResolve("reject")}
          disabled={blocked}
          aria-label={t("chat.approval.files.rejectAria", { id: approval.id })}
        >
          <Icon name="close" size={14} />
          {t("chat.approval.reject")}
        </Button>
        <Button
          variant="primary"
          size="sm"
          onClick={() => onResolve("approve")}
          disabled={blocked}
          aria-label={t("chat.approval.files.approveAria", { id: approval.id })}
        >
          <Icon name={approveIcon} size={14} />
          {approveLabel}
        </Button>
      </footer>
      <p className="chat-file-approval__settings">
        <Link to={LIBRARIAN_ACCESS_LINK} className="chat-trash-step__link">
          {t("chat.approval.files.settingsLink")}
          <Icon name="arrow-right" size={12} />
        </Link>
      </p>
      <details className="chat-tool-step__details">
        <summary className="chat-tool-step__details-summary">
          <span className="chat-tool-step__details-label">{t("chat.timeline.details")}</span>
        </summary>
        <div className="chat-tool-step__details-body">
          <dl className="chat-approval__meta">
            <div>
              <dt>{t("chat.approval.requested")}</dt>
              <dd>{formatRelative(approval.requested_at)}</dd>
            </div>
            <div>
              <dt>{t("chat.approval.tool")}</dt>
              <dd>
                {approval.tool_name} · #{approval.id}
              </dd>
            </div>
          </dl>
        </div>
      </details>
    </article>
  );
}

function diffLineClass(sign: "-" | "+", creating: boolean): string {
  if (creating) {
    return "chat-file-approval__diff-line";
  }
  return `chat-file-approval__diff-line ${sign === "-" ? "is-removed" : "is-added"}`;
}

function WriteApprovalCard(props: FileApprovalCardProps) {
  const { t, formatNumber } = useI18n();
  const preview = readWritePreview(props.approval);
  const creating = preview.action === "create";
  const allLines = creating ? diffLines("", preview.newStr) : diffLines(preview.oldStr, preview.newStr);
  // A long change draws its first lines only; the rest are counted.
  const lines = allLines.slice(0, creating ? PREVIEW_LINES : DIFF_MAX_LINES);
  const hiddenLines = allLines.length - lines.length;
  let change: string | null = null;
  if (!creating) {
    change = t("chat.approval.files.write.diffSummary", {
      removed: formatNumber(preview.linesRemoved),
      added: formatNumber(preview.linesAdded),
      version: formatNumber(preview.nextVersion ?? 0),
    });
  } else if (preview.sizeBytes !== null) {
    change = t("chat.approval.files.write.sizeAfter", { size: formatBytes(preview.sizeBytes) });
  }
  return (
    <FileApprovalShell
      {...props}
      icon="pencil"
      eyebrow={t("chat.approval.files.write.eyebrow")}
      title={t(creating ? "chat.approval.files.write.createTitle" : "chat.approval.files.write.editTitle")}
      risk={t(creating ? "chat.approval.files.write.riskCreate" : "chat.approval.files.write.risk")}
      approveLabel={t(
        creating ? "chat.approval.files.write.approveCreate" : "chat.approval.files.write.approveEdit",
      )}
      approveIcon="check"
    >
      <dl className="chat-file-approval__facts">
        <div>
          <dt>{t(creating ? "chat.approval.files.write.newFile" : "chat.approval.files.write.file")}</dt>
          <dd>
            {preview.fileId !== null ? (
              <span className="chat-file-approval__id">#{preview.fileId} </span>
            ) : null}
            <PathText path={preview.path} />
          </dd>
        </div>
        {change ? (
          <div>
            <dt>{t("chat.approval.files.write.change")}</dt>
            <dd>{change}</dd>
          </div>
        ) : null}
      </dl>
      {creating ? <CreatesFolders paths={preview.foldersToCreate} /> : null}
      {!creating && preview.newStr === "" ? (
        <p className="chat-file-approval__line">{t("chat.approval.files.write.deletesText")}</p>
      ) : null}
      {lines.length > 0 ? (
        <pre
          className="chat-approval__arguments chat-file-approval__diff"
          tabIndex={0}
          aria-label={t(
            creating ? "chat.approval.files.write.contentAria" : "chat.approval.files.write.diffAria",
          )}
        >
          {lines.map((line, index) => (
            <span
              // Lines can repeat; their order is the identity.
              key={index}
              className={diffLineClass(line.sign, creating)}
            >
              {creating ? null : (
                <>
                  <span className="visually-hidden">
                    {t(
                      line.sign === "-"
                        ? "chat.approval.files.write.removedLine"
                        : "chat.approval.files.write.addedLine",
                    )}
                  </span>
                  <span aria-hidden="true">{line.sign === "-" ? "− " : "+ "}</span>
                </>
              )}
              {line.text}
              {"\n"}
            </span>
          ))}
        </pre>
      ) : null}
      {hiddenLines > 0 ? (
        <p className="chat-approval__count">
          {t(
            hiddenLines === 1
              ? "chat.approval.files.write.moreLinesOne"
              : "chat.approval.files.write.moreLinesOther",
            { count: formatNumber(hiddenLines) },
          )}
        </p>
      ) : null}
      {preview.truncated ? (
        <p className="chat-approval__count">{t("chat.approval.files.write.truncated")}</p>
      ) : null}
    </FileApprovalShell>
  );
}

function MoveApprovalCard(props: FileApprovalCardProps) {
  const { t } = useI18n();
  const counts = useCountLabels();
  const preview = readMovePreview(props.approval);
  const folder = preview.kind === "folder";
  // A move that changes who can see the files always asks and says so.
  const changesAccess = preview.accessGained.length > 0 || preview.accessLost.length > 0;
  return (
    <FileApprovalShell
      {...props}
      icon="move"
      eyebrow={t("chat.approval.files.move.eyebrow")}
      title={t(folder ? "chat.approval.files.move.folderTitle" : "chat.approval.files.move.fileTitle")}
      risk={t(
        changesAccess ? "chat.approval.files.move.riskAccess" : "chat.approval.files.move.risk",
      )}
      approveLabel={t("chat.approval.files.move.approve")}
      approveIcon="move"
    >
      <dl className="chat-file-approval__facts chat-file-approval__route">
        <div>
          <dt>{t("chat.moveStep.from")}</dt>
          <dd>
            {preview.fileId !== null ? (
              <span className="chat-file-approval__id">
                {t("chat.approval.files.fileId", { id: preview.fileId })}{" "}
              </span>
            ) : null}
            <PathText path={preview.fromPath} />
          </dd>
        </div>
        <div>
          <dt>{t("chat.moveStep.to")}</dt>
          <dd>
            <PathText path={preview.toPath} />
          </dd>
        </div>
      </dl>
      {folder ? (
        <p className="chat-file-approval__line">
          {t("chat.approval.files.move.willMove", {
            files: counts.files(preview.files),
            folders: counts.folders(preview.folders),
          })}
        </p>
      ) : null}
      <CreatesFolders paths={preview.foldersToCreate} />
      {preview.mergeInto ? (
        <p className="chat-file-approval__line">
          <WithSlot
            text={(slot) => t("chat.approval.files.move.mergeInto", { path: slot })}
            slot={<PathText path={preview.mergeInto} />}
          />
        </p>
      ) : null}
      <AccessChange
        gained={preview.accessGained}
        lost={preview.accessLost}
        gainedKey="chat.approval.files.move.gainsAccess"
        lostKey="chat.approval.files.move.losesAccess"
      />
    </FileApprovalShell>
  );
}

function TrashDeleteBody({ preview }: { readonly preview: TrashDeletePreview }) {
  const { t, formatNumber } = useI18n();
  const counts = useCountLabels();
  const visible = preview.items.slice(0, APPROVAL_VISIBLE);
  // The preview lists the first entries; the server counts all of them.
  const hidden = Math.max(0, preview.itemCount - visible.length);
  const hasFolder = preview.items.some((item) => item.kind === "folder");
  return (
    <>
      <ul className="chat-trash-step__items">
        {visible.map((item) => (
          <li key={`${item.kind}-${item.path}`} className="chat-trash-step__item">
            <Icon name={item.kind === "folder" ? "folder" : "file"} size={13} />
            <span className="chat-trash-step__name">{item.name}</span>
            {item.fileId !== null ? (
              <span className="chat-trash-step__meta">#{item.fileId}</span>
            ) : null}
            <PathText path={item.path} />
            {item.kind === "folder" && item.fileCount !== null ? (
              <span className="chat-trash-step__meta">
                {t("chat.trashStep.folderSummary", { files: counts.files(item.fileCount) })}
              </span>
            ) : null}
          </li>
        ))}
        {hidden > 0 ? (
          <li className="chat-trash-step__meta">
            {t("chat.trashStep.more", { count: formatNumber(hidden) })}
          </li>
        ) : null}
      </ul>
      {hasFolder ? (
        <p className="chat-file-approval__line">
          {preview.folders > 0
            ? t("chat.approval.files.trash.willGo", {
                files: counts.files(preview.files),
                folders: counts.folders(preview.folders),
              })
            : t("chat.approval.files.trash.willGoFiles", { files: counts.files(preview.files) })}
        </p>
      ) : null}
    </>
  );
}

function TrashRestoreBody({ preview }: { readonly preview: TrashRestorePreview }) {
  const { t } = useI18n();
  let note: string | null = null;
  if (preview.kind === "folder" && preview.restoredPath === preview.originalPath && preview.renamedFiles > 0) {
    note = t("chat.approval.files.trash.restoreMerge");
  } else if (preview.renamed) {
    note = t("chat.approval.files.trash.restoreRenamed", { newName: baseName(preview.restoredPath) });
  }
  return (
    <>
      <ul className="chat-trash-step__items">
        <li className="chat-trash-step__item">
          <Icon name={preview.kind === "folder" ? "folder" : "file"} size={13} />
          <span className="chat-trash-step__name">{preview.name || baseName(preview.originalPath)}</span>
          {preview.ref ? <span className="chat-trash-step__meta">{preview.ref}</span> : null}
        </li>
      </ul>
      <p className="chat-file-approval__line">
        <WithSlot
          text={(slot) => t("chat.approval.files.trash.goesBack", { path: slot })}
          slot={<PathText path={preview.restoredPath} />}
        />
      </p>
      {note ? <p className="chat-file-approval__line">{note}</p> : null}
    </>
  );
}

function TrashApprovalCard(props: FileApprovalCardProps) {
  const { t } = useI18n();
  const preview = readTrashPreview(props.approval);
  const restoring = preview.action === "restore";
  return (
    <FileApprovalShell
      {...props}
      icon="paperBasket"
      eyebrow={t("chat.approval.files.trash.eyebrow")}
      title={t(restoring ? "chat.approval.files.trash.restoreTitle" : "chat.approval.files.trash.deleteTitle")}
      risk={t(restoring ? "chat.approval.files.trash.restoreRisk" : "chat.approval.files.trash.deleteRisk")}
      approveLabel={t(
        restoring ? "chat.approval.files.trash.approveRestore" : "chat.approval.files.trash.approveDelete",
      )}
      approveIcon={restoring ? "history" : "paperBasket"}
    >
      {preview.action === "restore" ? (
        <TrashRestoreBody preview={preview} />
      ) : (
        <TrashDeleteBody preview={preview} />
      )}
    </FileApprovalShell>
  );
}

/**
 * A library change waiting for the person, chosen by tool: a text write, a
 * move, or a paper-basket change. Asked only when the person's Librarian
 * access says so; the preview comes from a dry run on the server.
 */
export function FileApprovalCard(props: FileApprovalCardProps) {
  if (props.approval.tool_name === "text_edit") {
    return <WriteApprovalCard {...props} />;
  }
  if (props.approval.tool_name === "move_file_directory") {
    return <MoveApprovalCard {...props} />;
  }
  return <TrashApprovalCard {...props} />;
}
