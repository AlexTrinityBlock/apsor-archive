import { Badge } from "../../component/Badge";
import { Button } from "../../component/Button";
import { Icon } from "../../component/Icon";
import { useI18n } from "../../i18n";
import type { AgentApprovalSchema } from "../../generated-apis-types/schemas";
import { isRecord, numberValue, stringValue } from "../types";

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
      <p className="chat-memory-step__ids">
        {preview.supersedes.length > 0
          ? preview.supersedes
              .map((id) => t("chat.approval.crystalId", { id }))
              .join(", ")
          : t("chat.approval.noMemoryId")}
      </p>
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
  const { t, formatDateTime, formatRelative, formatNumber } = useI18n();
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
            {t(
              preview.contentChars === 1
                ? "chat.approval.charactersStoredOne"
                : "chat.approval.charactersStoredOther",
              { count: formatNumber(preview.contentChars) },
            )}
          </p>
        ) : null}
      </div>
    </details>
  );
}

function ApprovalCard({
  approval,
  disabled,
  archived,
  onResolve,
}: {
  readonly approval: AgentApprovalSchema;
  readonly disabled: boolean;
  readonly archived: boolean;
  readonly onResolve: (decision: "approve" | "reject") => void;
}) {
  const { t } = useI18n();
  const preview = readPreview(approval);
  const deprecating = preview.mode === "deprecate";
  const blocked = disabled || archived;

  return (
    <article
      className="chat-result chat-tool-step chat-memory-step chat-approval"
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
          <Badge tone="ochre">{t("chat.approval.pending")}</Badge>
        </span>
      </header>

      <ApprovalProposal preview={preview} deprecating={deprecating} />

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
 * Persisted Save Memory blocks awaiting a decision, in stream order.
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
  if (approvals.length === 0) {
    return null;
  }
  return (
    <div className="chat-approvals chat-tool-flow" aria-live="polite">
      {approvals.map((approval) => (
        <ApprovalCard
          key={approval.id}
          approval={approval}
          disabled={disabled}
          archived={archived}
          onResolve={(decision) => onResolve(approval, decision)}
        />
      ))}
    </div>
  );
}
