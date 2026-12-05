import { useEffect } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router-dom";

import { Badge } from "../../component/Badge";
import { Icon } from "../../component/Icon";
import { useI18n } from "../../i18n";
import { invalidateAfterTrashChange } from "../../../lib/archive-query-keys";
import { libraryFileUrl, libraryFolderUrl } from "../../../lib/library-url";
import { fileRefText } from "../file-ref";
import type { ToolResultMeta } from "../types";
import { stringValue } from "../types";
import {
  readTrashStep,
  TRASH_STEP_VISIBLE,
  trashStepBadge,
  trashStepChangesArchive,
  trashStepLink,
  trashStepState,
  trashStepTitle,
  type TrashStepContent,
  type TrashStepItem,
} from "../trash-step";
import { PathText, WithSlot } from "./FilePathText";
import { ToolErrorDetail, ToolFullRecord } from "./ToolFullRecord";

function parentOf(path: string): string {
  const parts = path.split("/").filter(Boolean);
  return parts.length <= 1 ? "/" : `/${parts.slice(0, -1).join("/")}`;
}

function baseName(path: string): string {
  const parts = path.split("/").filter(Boolean);
  return parts[parts.length - 1] ?? path;
}

function ItemLine({ item }: { readonly item: TrashStepItem }) {
  const { t, formatNumber } = useI18n();
  const folder = item.kind === "folder";
  let files: string | null = null;
  if (item.fileCount !== null) {
    const key = item.fileCount === 1 ? "trash.row.filesOne" : "trash.row.filesOther";
    files = t(key, { count: formatNumber(item.fileCount) });
  }
  return (
    <li className="chat-trash-step__item">
      <Icon name={folder ? "folder" : "file"} size={13} />
      <span className="chat-trash-step__name">{item.name}</span>
      {folder && files ? (
        <span className="chat-trash-step__meta">
          {t("chat.trashStep.folderSummary", { files })}
        </span>
      ) : null}
      {item.parent ? (
        <span className="chat-trash-step__meta">
          {t("chat.trashStep.from", { path: item.parent })}
        </span>
      ) : null}
    </li>
  );
}

/** "48 files and 6 folders are in the paper basket now." after a folder delete. */
function BasketCounts({ content }: { readonly content: TrashStepContent }) {
  const { t, formatNumber } = useI18n();
  const files = t(content.deletedFiles === 1 ? "trash.row.filesOne" : "trash.row.filesOther", {
    count: formatNumber(content.deletedFiles),
  });
  if (content.deletedFolders > 0) {
    const folders = t(
      content.deletedFolders === 1 ? "trash.row.foldersOne" : "trash.row.foldersOther",
      { count: formatNumber(content.deletedFolders) },
    );
    return (
      <p className="chat-trash-step__line">
        {t("chat.trashStep.inBasketFilesFolders", { files, folders })}
      </p>
    );
  }
  if (content.deletedFiles > 1) {
    return <p className="chat-trash-step__line">{t("chat.trashStep.inBasketFiles", { files })}</p>;
  }
  return null;
}

/** What a declined delete or restore asked for, read from the call arguments. */
function DeclinedBody({ content }: { readonly content: TrashStepContent }) {
  const { t } = useI18n();
  let item = null;
  if (content.action === "restore" && content.ref) {
    item = <code className="chat-file-approval__path">{content.ref}</code>;
  } else if (content.fileId !== null) {
    item = <code className="chat-file-approval__path">{fileRefText(content.fileId)}</code>;
  } else if (content.path) {
    item = <PathText path={content.path} />;
  }
  if (item === null) {
    return null;
  }
  const key =
    content.action === "restore" ? "chat.trashStep.declinedRestore" : "chat.trashStep.declinedDelete";
  return (
    <div className="chat-trash-step__body">
      <p className="chat-trash-step__line">
        <WithSlot text={(slot) => t(key, { item: slot })} slot={item} />
      </p>
    </div>
  );
}

function TrashStepBody({ content }: { readonly content: TrashStepContent }) {
  const { t, formatNumber } = useI18n();
  if (content.action === "restore") {
    if (!content.restoredPath) {
      return null;
    }
    const folder = parentOf(content.restoredPath);
    const target = content.fileId
      ? libraryFileUrl(content.fileId)
      : libraryFolderUrl(content.restoredPath);
    let line = t("chat.trashStep.backIn", { folder });
    if (content.merged && content.renamedFiles > 0) {
      line = t("chat.trashStep.merged", {
        folder,
        count: formatNumber(content.renamedFiles),
      });
    } else if (content.renamed && !content.merged) {
      line = t("chat.trashStep.renamed", { newName: baseName(content.restoredPath), folder });
    }
    return (
      <div className="chat-trash-step__body">
        <p className="chat-trash-step__line">{line}</p>
        <Link to={target} className="chat-trash-step__link">
          {t("chat.trashStep.openLibrary")}
          <Icon name="arrow-right" size={12} />
        </Link>
      </div>
    );
  }
  const visible = content.items.slice(0, TRASH_STEP_VISIBLE);
  const hidden = Math.max(0, content.count - visible.length);
  return (
    <div className="chat-trash-step__body">
      {content.action === "list" ? (
        <p className="chat-trash-step__line">
          {t("chat.trashStep.listCount", { count: formatNumber(content.count) })}
        </p>
      ) : null}
      {content.action === "search" && content.query ? (
        <p className="chat-trash-step__line">
          {t("chat.trashStep.searchCount", {
            count: formatNumber(content.count),
            q: content.query,
          })}
        </p>
      ) : null}
      {visible.length > 0 ? (
        <ul className="chat-trash-step__items">
          {visible.map((item, index) => (
            <ItemLine key={`${item.path}-${index}`} item={item} />
          ))}
          {hidden > 0 ? (
            <li className="chat-trash-step__meta">
              {t("chat.trashStep.more", { count: formatNumber(hidden) })}
            </li>
          ) : null}
        </ul>
      ) : null}
      {content.action === "delete" ? <BasketCounts content={content} /> : null}
      <p className="chat-trash-step__line">
        {content.action === "delete" ? (
          <span className="chat-trash-step__reassure">{t("chat.trashStep.onlyYou")} </span>
        ) : null}
        <Link to={trashStepLink(content)} className="chat-trash-step__link">
          {t("chat.trashStep.open")}
          <Icon name="arrow-right" size={12} />
        </Link>
      </p>
    </div>
  );
}

interface TrashStepCardProps {
  readonly meta: ToolResultMeta;
  readonly step?: number | null;
  readonly entryId?: number | null;
  readonly callId?: string | null;
  readonly selected?: boolean;
  readonly onSelect?: (callId: string) => void;
}

/**
 * One `trash` tool call in the chat, in stream order with the other steps:
 * what the librarian set aside, restored, or looked for in the paper basket,
 * with a link to it. The librarian can never delete forever, so the card
 * reassures the person that only they can.
 */
export function TrashStepCard({
  meta,
  step = null,
  entryId = null,
  callId = null,
  selected = false,
  onSelect,
}: TrashStepCardProps) {
  const { t } = useI18n();
  const state = trashStepState(meta.status, meta.errorCode);
  const content = readTrashStep(meta.arguments, meta.data);
  const badge = trashStepBadge(content, state);
  const detail = meta.detail ?? stringValue(meta.data?.detail);
  const queryClient = useQueryClient();
  const changed = trashStepChangesArchive(content, state);
  // A delete or restore by the librarian changes the basket and the Library:
  // refresh them (and any open file) so no view shows the old place.
  useEffect(() => {
    if (changed) {
      invalidateAfterTrashChange(queryClient);
    }
  }, [callId, changed, queryClient]);
  const className = [
    "chat-result",
    "chat-tool-step",
    "chat-trash-step",
    `is-${state}`,
    selected ? "is-active" : null,
    state === "failed" ? "is-error" : null,
  ]
    .filter(Boolean)
    .join(" ");

  return (
    <article
      className={className}
      aria-busy={state === "working" || undefined}
      data-call-id={callId ?? undefined}
    >
      <header className="chat-result__head chat-tool-step__head">
        <span className="chat-result__mark" aria-hidden="true">
          <Icon name="paperBasket" size={15} />
        </span>
        <div className="chat-result__heading">
          <p className="eyebrow">{t("chat.trashStep.label")}</p>
          <h3>
            {t(trashStepTitle(content, state), {
              count: String(content.count),
              name: content.items[0]?.name ?? "",
              path: content.path ?? "",
            })}
          </h3>
        </div>
        <span className="chat-tool-step__badges">
          <Badge tone={badge.tone}>{t(badge.key)}</Badge>
        </span>
        {callId && onSelect ? (
          <button
            type="button"
            className="chat-tool-step__inspect"
            onClick={() => onSelect(callId)}
            aria-pressed={selected}
            title={t("chat.tool.inspect")}
          >
            <Icon name="command" size={11} />
            {t("chat.timeline.inspect")}
          </button>
        ) : null}
      </header>

      {state === "done" ? <TrashStepBody content={content} /> : null}
      {state === "working" ? (
        <p className="chat-memory-step__note" role="status">
          <span className="chat-pulse" aria-hidden="true" />
          {t("chat.trashStep.workingNote")}
        </p>
      ) : null}
      {state === "declined" ? <DeclinedBody content={content} /> : null}
      {state === "declined" ? (
        <p className="chat-memory-step__note" role="status">
          <Icon name="info" size={13} />
          {t("chat.approval.files.declinedNote")}
        </p>
      ) : null}
      {state === "failed" ? (
        <p className="chat-memory-step__note is-error" role="status">
          <Icon name="info" size={13} />
          {t("chat.trashStep.failedNote")}
        </p>
      ) : null}

      <details className="chat-tool-step__details">
        <summary className="chat-tool-step__details-summary">
          <span className="chat-tool-step__details-label">{t("chat.timeline.details")}</span>
        </summary>
        <div className="chat-tool-step__details-body">
          <p className="chat-result__meta chat-tool-step__meta">
            {step !== null ? <span>{t("chat.timeline.step", { step })}</span> : null}
            {entryId !== null ? <span>{t("chat.tool.entry", { id: entryId })}</span> : null}
            {callId ? (
              <span className="chat-tool-step__call" title={callId}>
                {t("chat.timeline.callId", { id: callId })}
              </span>
            ) : null}
            {meta.errorCode ? (
              <span className="chat-result__error-code">
                {t("chat.timeline.errorCode", { code: meta.errorCode })}
              </span>
            ) : null}
          </p>
          {(state === "failed" || state === "declined") && detail ? (
            <ToolErrorDetail detail={detail} />
          ) : null}
          <ToolFullRecord raw={meta.rawResult} data={meta.data} />
        </div>
      </details>
    </article>
  );
}
