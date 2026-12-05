import { useEffect } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router-dom";

import { invalidateAfterMove } from "../../../lib/archive-query-keys";
import { libraryFileUrl, libraryFolderUrl } from "../../../lib/library-url";
import { Badge } from "../../component/Badge";
import { Icon } from "../../component/Icon";
import { useI18n } from "../../i18n";
import {
  isNameTaken,
  MOVE_STEP_COLLISIONS_VISIBLE,
  MOVE_STEP_FOLDERS_VISIBLE,
  moveRefusalLine,
  moveStepBadge,
  moveStepState,
  moveStepTitle,
  readMoveStep,
  type MoveStepContent,
} from "../move-step";
import type { ToolResultMeta } from "../types";
import { stringValue } from "../types";
import { AccessChange } from "./AccessChange";
import { FileRef, PathList, PathText, WithSlot } from "./FilePathText";
import { ToolErrorDetail, ToolFullRecord } from "./ToolFullRecord";

function parentOf(path: string): string {
  const parts = path.split("/").filter(Boolean);
  return parts.length <= 1 ? "/" : `/${parts.slice(0, -1).join("/")}`;
}

function useCounts() {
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

function Route({ content }: { readonly content: MoveStepContent }) {
  const { t } = useI18n();
  return (
    <dl className="chat-file-approval__facts chat-file-approval__route">
      <div>
        <dt>{t("chat.moveStep.from")}</dt>
        <dd>
          {content.kind === "file" && content.fileId !== null ? (
            <FileRef fileId={content.fileId} />
          ) : null}
          {content.fromPath ? <PathText path={content.fromPath} /> : null}
        </dd>
      </div>
      <div>
        <dt>{t("chat.moveStep.to")}</dt>
        <dd>
          <PathText path={content.toPath} />
        </dd>
      </div>
    </dl>
  );
}

function CreatedFolders({ content }: { readonly content: MoveStepContent }) {
  const { t, formatNumber } = useI18n();
  if (content.createdFolders.length === 0) {
    return null;
  }
  const total = content.createdFolderCount;
  return (
    <p className="chat-trash-step__line">
      <WithSlot
        text={(slot) =>
          total === 1
            ? t("chat.moveStep.createdOne", { paths: slot })
            : t("chat.moveStep.createdOther", { count: formatNumber(total), paths: slot })
        }
        slot={<PathList paths={content.createdFolders} total={total} visible={MOVE_STEP_FOLDERS_VISIBLE} />}
      />
    </p>
  );
}

function MovedBody({ content }: { readonly content: MoveStepContent }) {
  const { t } = useI18n();
  const counts = useCounts();
  const target =
    content.kind === "file" && content.fileId !== null
      ? libraryFileUrl(content.fileId)
      : libraryFolderUrl(content.toPath);
  const mergeInto = content.mergeInto;
  return (
    <div className="chat-trash-step__body">
      <Route content={content} />
      {content.kind === "folder" ? (
        <p className="chat-trash-step__line">
          {t("chat.moveStep.movedSummary", {
            files: counts.files(content.movedFiles),
            folders: counts.folders(content.movedFolders),
          })}
        </p>
      ) : null}
      {mergeInto ? (
        <p className="chat-trash-step__line">
          <WithSlot
            text={(slot) => t("chat.moveStep.merged", { path: slot })}
            slot={<PathText path={mergeInto} />}
          />
        </p>
      ) : null}
      <CreatedFolders content={content} />
      <AccessChange
        gained={content.accessGained}
        lost={content.accessLost}
        gainedKey="chat.moveStep.accessGained"
        lostKey="chat.moveStep.accessLost"
      />
      <p className="chat-trash-step__line">
        <Link to={target} className="chat-trash-step__link">
          {t("chat.moveStep.openLibrary")}
          <Icon name="arrow-right" size={12} />
        </Link>
      </p>
    </div>
  );
}

function NameTakenBody({ content }: { readonly content: MoveStepContent }) {
  const { t, formatNumber } = useI18n();
  const visible = content.collisions.slice(0, MOVE_STEP_COLLISIONS_VISIBLE);
  // The server lists up to 50 taken names and counts all of them.
  const total = content.collisionCount;
  const hidden = Math.max(0, total - visible.length);
  // A file's own new path is taken: name its folder; a merge names the target.
  const folder = content.collisions.includes(content.toPath)
    ? parentOf(content.toPath)
    : content.toPath || parentOf(visible[0] ?? "/");
  return (
    <div className="chat-trash-step__body">
      <p className="chat-trash-step__line">
        <WithSlot
          text={(slot) =>
            total === 1
              ? t("chat.moveStep.nameTakenOne", { folder: slot })
              : t("chat.moveStep.nameTakenOther", { count: formatNumber(total), folder: slot })
          }
          slot={<PathText path={folder} />}
        />
      </p>
      <ul className="chat-trash-step__items">
        {visible.map((path) => (
          <li key={path} className="chat-trash-step__item">
            <Icon name="file" size={13} />
            <PathText path={path} />
          </li>
        ))}
        {hidden > 0 ? (
          <li className="chat-trash-step__meta">
            {t("chat.moveStep.more", { count: formatNumber(hidden) })}
          </li>
        ) : null}
      </ul>
      <p className="chat-trash-step__line">{t("chat.moveStep.toldWhich")}</p>
    </div>
  );
}

function RefusedBody({
  content,
  errorCode,
}: {
  readonly content: MoveStepContent;
  readonly errorCode: string | null;
}) {
  const { t } = useI18n();
  if (isNameTaken(errorCode) && content.collisions.length > 0) {
    return <NameTakenBody content={content} />;
  }
  const line = moveRefusalLine(errorCode);
  const path = errorCode === "move_source_missing" ? content.fromPath : content.toPath;
  return (
    <div className="chat-trash-step__body">
      <Route content={content} />
      {line ? (
        <p className="chat-trash-step__line">
          <WithSlot text={(slot) => t(line, { path: slot })} slot={<PathText path={path} />} />
        </p>
      ) : null}
    </div>
  );
}

interface MoveStepCardProps {
  readonly meta: ToolResultMeta;
  readonly step?: number | null;
  readonly entryId?: number | null;
  readonly callId?: string | null;
  readonly selected?: boolean;
  readonly onSelect?: (callId: string) => void;
}

/**
 * One `move_file_directory` call in the chat: where a file or folder went,
 * the folders made on the way, and a link to its new place. A refused move
 * changed nothing and says why; a taken name lists the paths.
 */
export function MoveStepCard({
  meta,
  step = null,
  entryId = null,
  callId = null,
  selected = false,
  onSelect,
}: MoveStepCardProps) {
  const { t } = useI18n();
  const state = moveStepState(meta.status, meta.errorCode);
  const content = readMoveStep(meta.arguments, meta.data);
  const counts = useCounts();
  const badge = moveStepBadge(state);
  const detail = meta.detail ?? stringValue(meta.data?.detail);
  const queryClient = useQueryClient();
  const moved = state === "done";
  // A finished move changes paths across the Library: refresh its views.
  useEffect(() => {
    if (moved) {
      invalidateAfterMove(queryClient);
    }
  }, [callId, moved, queryClient]);
  const className = [
    "chat-result",
    "chat-tool-step",
    "chat-trash-step",
    "chat-move-step",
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
          <Icon name="move" size={15} />
        </span>
        <div className="chat-result__heading">
          <p className="eyebrow">{t("chat.moveStep.label")}</p>
          <h3>{t(moveStepTitle(content, state), { files: counts.files(content.movedFiles) })}</h3>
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

      {state === "done" ? <MovedBody content={content} /> : null}
      {state === "refused" ? <RefusedBody content={content} errorCode={meta.errorCode} /> : null}
      {state === "working" ? (
        <p className="chat-memory-step__note" role="status">
          <span className="chat-pulse" aria-hidden="true" />
          {t("chat.moveStep.workingNote")}
        </p>
      ) : null}
      {state === "declined" && (content.fromPath || content.toPath) ? (
        <div className="chat-trash-step__body">
          <Route content={content} />
        </div>
      ) : null}
      {state === "declined" ? (
        <p className="chat-memory-step__note" role="status">
          <Icon name="info" size={13} />
          {t("chat.approval.files.declinedNote")}
        </p>
      ) : null}
      {state === "failed" ? (
        <p className="chat-memory-step__note is-error" role="status">
          <Icon name="info" size={13} />
          {t("chat.moveStep.failedNote")}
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
          {state !== "done" && state !== "working" && detail ? <ToolErrorDetail detail={detail} /> : null}
          <ToolFullRecord raw={meta.rawResult} data={meta.data} />
        </div>
      </details>
    </article>
  );
}
