import { useEffect, useRef } from "react";

import { Button } from "../../component/Button";
import { Icon } from "../../component/Icon";
import { useI18n } from "../../i18n";
import type { AgentApprovalSchema } from "../../generated-apis-types/schemas";
import { focusAfterDecision } from "../approval-focus";
import { isFileApprovalTool } from "../file-approval";
import { isRecord, numberValue, stringValue } from "../types";
import { isGoogleApproval } from "../google-approval";
import { isScheduleApproval } from "../schedule-approval";
import type { ScheduleGrant } from "../../schedules/schedule-rules";
import { FileApprovalCard } from "./FileApprovalCard";
import { GoogleApprovalCard } from "./GoogleApprovalCard";
import { ScheduleApprovalCard } from "./ScheduleApprovalCard";
import { MemoryIdList } from "./MemoryStepCard";
import {
  ApprovalBadge,
  ApprovalNotice,
  blockedButtonProps,
  isApprovalExpired,
} from "./ApprovalState";

interface ApprovalStackProps {
  readonly approvals: readonly AgentApprovalSchema[];
  readonly disabled?: boolean;
  readonly archived?: boolean;
  /**
   * Resolve one approval. The caller hides the block at once and continues
   * the conversation in the live turn; nothing here waits for the write.
   */
  readonly onResolve: (
    approval: AgentApprovalSchema,
    decision: "approve" | "reject",
    grants?: readonly ScheduleGrant[],
  ) => void;
}

interface ApprovalPreview {
  readonly mode: "save" | "deprecate";
  readonly content: string;
  readonly supersedes: readonly number[];
  readonly reason: string | null;
  readonly occurredAt: string | null;
  readonly risk: string | null;
  readonly contentChars: number | null;
}

function readPreview(approval: AgentApprovalSchema): ApprovalPreview {
  const preview = isRecord(approval.preview) ? approval.preview : {};
  const rawSupersedes = preview.supersedes;
  const supersedes = Array.isArray(rawSupersedes)
    ? rawSupersedes.flatMap((item) => {
        const value = numberValue(item);
        return value === null ? [] : [value];
      })
    : [];
  return {
    mode: stringValue(preview.mode) === "deprecate" ? "deprecate" : "save",
    content: stringValue(preview.content) ?? "",
    supersedes,
    reason: stringValue(preview.reason),
    occurredAt: stringValue(preview.occurred_at),
    risk: stringValue(preview.risk),
    contentChars: numberValue(preview.content_chars),
  };
}

/** The always-visible proposal: the memory text, or the ids to retire. */
function ApprovalProposal({
  preview,
  deprecating,
}: {
  readonly preview: ApprovalPreview;
  readonly deprecating: boolean;
}) {
  const { t } = useI18n();
  if (!deprecating) {
    return <p className="chat-memory-step__text">{preview.content}</p>;
  }
  return (
    <div className="chat-memory-step__retire">
      <MemoryIdList ids={preview.supersedes} />
      {preview.reason ? (
        <p className="chat-approval__reason">
          <span>{t("chat.approval.reason")}</span>
          {preview.reason}
        </p>
      ) : null}
    </div>
  );
}

/** Collapsed metadata, matching the tool-step details disclosure. */
function ApprovalDetails({
  approval,
  preview,
  deprecating,
}: {
  readonly approval: AgentApprovalSchema;
  readonly preview: ApprovalPreview;
  readonly deprecating: boolean;
}) {
  const { t, formatDateTime, formatRelative, tp } = useI18n();
  const targets =
    preview.supersedes.length > 0
      ? preview.supersedes.map((id) => `#${id}`).join(", ")
      : t("chat.approval.noExistingMemory");
  return (
    <details className="chat-tool-step__details">
      <summary className="chat-tool-step__details-summary">
        <span className="chat-tool-step__details-label">
          {t("chat.timeline.details")}
        </span>
      </summary>
      <div className="chat-tool-step__details-body">
        <dl className="chat-approval__meta">
          <div>
            <dt>
              {deprecating
                ? t("chat.approval.targets")
                : t("chat.approval.supersedes")}
            </dt>
            <dd>{targets}</dd>
          </div>
          {deprecating ? null : (
            <div>
              <dt>{t("chat.approval.occurred")}</dt>
              <dd>
                {preview.occurredAt
                  ? formatDateTime(preview.occurredAt)
                  : t("chat.approval.now")}
              </dd>
            </div>
          )}
          <div>
            <dt>{t("chat.approval.requested")}</dt>
            <dd>{formatRelative(approval.requested_at)}</dd>
          </div>
          <div>
            <dt>{t("chat.approval.tool")}</dt>
            <dd>{approval.tool_name}</dd>
          </div>
        </dl>
        <p className="chat-approval__risk">
          <Icon name="info" size={14} />
          {preview.risk ??
            (deprecating
              ? t("chat.approval.riskDeprecate")
              : t("chat.approval.riskSave"))}
        </p>
        {!deprecating &&
        preview.contentChars !== null &&
        preview.contentChars > 0 ? (
          <p className="chat-approval__count">
            {tp("chat.approval.charactersStored", preview.contentChars)}
          </p>
        ) : null}
      </div>
    </details>
  );
}

interface ApprovalCardProps {
  readonly approval: AgentApprovalSchema;
  readonly disabled: boolean;
  readonly archived: boolean;
  /** `grants`: the Google actions ticked on a schedule request's card. */
  readonly onResolve: (decision: "approve" | "reject", grants?: readonly ScheduleGrant[]) => void;
}

/**
 * An MCP tool call waiting for the person: the server, the tool, and every
 * argument that would be sent, shown in full before anything leaves the
 * archive. Server and tool names come from the server and stay verbatim.
 */
function McpApprovalCard({
  approval,
  disabled,
  archived,
  onResolve,
}: ApprovalCardProps) {
  const { t } = useI18n();
  const preview = isRecord(approval.preview) ? approval.preview : {};
  const server = stringValue(preview.server) ?? "";
  const tool = stringValue(preview.mcp_tool) ?? "";
  const argumentsJson = stringValue(preview.arguments_json) ?? "{}";
  const truncated = preview.arguments_truncated === true;
  const empty = argumentsJson.trim() === "{}";
  const expired = isApprovalExpired(approval);
  const blocked = disabled || archived || expired;
  return (
    <article
      className={`chat-result chat-tool-step chat-approval chat-approval--mcp${expired ? " chat-approval--expired" : ""}`}
      role="group"
      aria-label={t("chat.approval.mcp.aria")}
    >
      <header className="chat-result__head chat-tool-step__head">
        <span className="chat-result__mark" aria-hidden="true">
          <Icon name="workshopDoor" size={15} />
        </span>
        <div className="chat-result__heading">
          <p className="eyebrow">{t("chat.approval.mcp.eyebrow")}</p>
          <h3>{t("chat.approval.mcp.title")}</h3>
        </div>
        <span className="chat-tool-step__badges">
          <ApprovalBadge approval={approval} />
        </span>
      </header>
      <dl className="chat-approval__meta chat-approval__meta--mcp">
        <div>
          <dt>{t("chat.approval.mcp.server")}</dt>
          <dd>
            <code>{server}</code>
          </dd>
        </div>
        <div>
          <dt>{t("chat.approval.mcp.tool")}</dt>
          <dd>
            <code>{tool}</code>
          </dd>
        </div>
      </dl>
      <p className="chat-approval__label">{t("chat.approval.mcp.arguments")}</p>
      {empty ? (
        <p className="chat-approval__count">{t("chat.approval.mcp.noArguments")}</p>
      ) : (
        <pre className="chat-approval__arguments" tabIndex={0}>
          {argumentsJson}
        </pre>
      )}
      {truncated ? (
        <p className="chat-approval__count">{t("chat.approval.mcp.truncated")}</p>
      ) : null}
      <p className="chat-approval__risk">
        <Icon name="info" size={14} />
        {t("chat.approval.mcp.risk")}
      </p>
      <ApprovalNotice approval={approval} archived={archived} />
      <footer className="chat-approval__actions">
        <Button
          variant="secondary"
          size="sm"
          onClick={() => onResolve("reject")}
          disabled={blocked}
          {...blockedButtonProps(approval, blocked)}
          aria-label={t("chat.approval.mcp.rejectAria", { id: approval.id })}
        >
          <Icon name="close" size={14} />
          {t("chat.approval.reject")}
        </Button>
        <Button
          variant="primary"
          size="sm"
          onClick={() => onResolve("approve")}
          disabled={blocked}
          {...blockedButtonProps(approval, blocked)}
          aria-label={t("chat.approval.mcp.approveAria", { id: approval.id })}
        >
          <Icon name="check" size={14} />
          {t("chat.approval.mcp.approve")}
        </Button>
      </footer>
    </article>
  );
}

function ApprovalCard(props: ApprovalCardProps) {
  // `mcp` (archive-tools-v35) and the retired `mcp_call` of older
  // conversations both ask before a remote tool runs.
  if (
    props.approval.tool_name === "mcp" ||
    props.approval.tool_name === "mcp_call"
  ) {
    return <McpApprovalCard {...props} />;
  }
  // The agent's schedule request with mail and calendar permissions (v45).
  if (isScheduleApproval(props.approval)) {
    return <ScheduleApprovalCard {...props} />;
  }
  // A Gmail send or trash, or a Google Calendar change (archive-tools-v44).
  if (isGoogleApproval(props.approval)) {
    return <GoogleApprovalCard {...props} />;
  }
  // A library change the person's Librarian access asks about.
  if (isFileApprovalTool(props.approval.tool_name)) {
    return <FileApprovalCard {...props} />;
  }
  return <MemoryApprovalCard {...props} />;
}

function MemoryApprovalCard({
  approval,
  disabled,
  archived,
  onResolve,
}: ApprovalCardProps) {
  const { t } = useI18n();
  const preview = readPreview(approval);
  const deprecating = preview.mode === "deprecate";
  const expired = isApprovalExpired(approval);
  const blocked = disabled || archived || expired;

  return (
    <article
      className={`chat-result chat-tool-step chat-memory-step chat-approval${expired ? " chat-approval--expired" : ""}`}
      role="group"
      aria-label={
        deprecating
          ? t("chat.approval.deprecationAria")
          : t("chat.approval.writeAria")
      }
    >
      <header className="chat-result__head chat-tool-step__head">
        <span className="chat-result__mark" aria-hidden="true">
          <Icon name={deprecating ? "history" : "memory"} size={15} />
        </span>
        <div className="chat-result__heading">
          <p className="eyebrow">{t("chat.memoryStep.eyebrow")}</p>
          <h3>
            {deprecating
              ? t("chat.approval.deprecateTitle")
              : t("chat.approval.writeTitle")}
          </h3>
        </div>
        <span className="chat-tool-step__badges">
          <ApprovalBadge approval={approval} />
        </span>
      </header>

      <ApprovalProposal preview={preview} deprecating={deprecating} />

      <ApprovalNotice approval={approval} archived={archived} />

      <footer className="chat-approval__actions">
        <Button
          variant="secondary"
          size="sm"
          onClick={() => onResolve("reject")}
          disabled={blocked}
          {...blockedButtonProps(approval, blocked)}
          aria-label={t("chat.approval.rejectAria", { id: approval.id })}
        >
          <Icon name="close" size={14} />
          {t("chat.approval.reject")}
        </Button>
        <Button
          variant="primary"
          size="sm"
          onClick={() => onResolve("approve")}
          disabled={blocked}
          {...blockedButtonProps(approval, blocked)}
          aria-label={
            deprecating
              ? t("chat.approval.approveDeprecationAria", { id: approval.id })
              : t("chat.approval.approveWriteAria", { id: approval.id })
          }
        >
          <Icon name={deprecating ? "history" : "check"} size={14} />
          {deprecating
            ? t("chat.approval.approveDeprecation")
            : t("chat.approval.approveWrite")}
        </Button>
      </footer>

      <ApprovalDetails
        approval={approval}
        preview={preview}
        deprecating={deprecating}
      />
    </article>
  );
}

/**
 * Persisted approvals awaiting a decision (Save Memory, MCP calls, library
 * changes, and Google actions), in stream order.
 *
 * The blocks come from the durable approvals endpoint, so they reappear after
 * a reload while the run is waiting. Pressing a decision hands off to the
 * page, which removes the block and shows the write in the live turn.
 */
export function ApprovalStack({
  approvals,
  disabled = false,
  archived = false,
  onResolve,
}: ApprovalStackProps) {
  // Where focus goes once the decided card unmounts: the next waiting
  // approval, else the step card the decision produces.
  const afterDecision = useRef<{ readonly nextId: number | null; readonly callId: string } | null>(
    null,
  );
  useEffect(() => {
    const target = afterDecision.current;
    if (target === null || approvals.some((item) => item.tool_call_id === target.callId)) {
      return undefined;
    }
    afterDecision.current = null;
    return focusAfterDecision(target.nextId, target.callId);
  }, [approvals]);
  if (approvals.length === 0) {
    return null;
  }
  const decide = (
    approval: AgentApprovalSchema,
    decision: "approve" | "reject",
    grants?: readonly ScheduleGrant[],
  ) => {
    const index = approvals.findIndex((item) => item.id === approval.id);
    const next = approvals[index + 1] ?? approvals[index - 1] ?? null;
    afterDecision.current = { nextId: next?.id ?? null, callId: approval.tool_call_id };
    onResolve(approval, decision, grants);
  };
  return (
    <div className="chat-approvals chat-tool-flow" aria-live="polite">
      {approvals.map((approval) => (
        <div key={approval.id} data-approval-id={approval.id}>
          <ApprovalCard
            approval={approval}
            disabled={disabled}
            archived={archived}
            onResolve={(decision, grants) => decide(approval, decision, grants)}
          />
        </div>
      ))}
    </div>
  );
}

const NO_DECISION = () => undefined;

/**
 * Approvals a schedule expired (a newer run started, or the schedule was
 * deleted), shown after the step that asked for them. The cards keep their
 * full content so the person sees exactly what was not done.
 */
export function ExpiredApprovals({
  approvals,
}: {
  readonly approvals: readonly AgentApprovalSchema[];
}) {
  if (approvals.length === 0) {
    return null;
  }
  return (
    <div className="chat-approvals chat-tool-flow">
      {approvals.map((approval) => (
        <div key={approval.id} data-approval-id={approval.id}>
          <ApprovalCard
            approval={approval}
            disabled
            archived={false}
            onResolve={NO_DECISION}
          />
        </div>
      ))}
    </div>
  );
}
