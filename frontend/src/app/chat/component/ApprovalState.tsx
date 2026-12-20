import { Badge } from "../../component/Badge";
import type { AgentApprovalSchema } from "../../generated-apis-types/schemas";
import { useI18n } from "../../i18n";
import { expiredApprovalKey } from "../schedule";

/**
 * The parts every approval card shares for its state: the header badge and
 * the notice under the proposal. A card a schedule expired keeps its content
 * readable; only the badge turns neutral and the notice says what happened.
 */
export function isApprovalExpired(approval: AgentApprovalSchema): boolean {
  return approval.status === "expired";
}

/** The element id of an approval's state notice, for `aria-describedby`. */
export function approvalNoticeId(approval: AgentApprovalSchema): string {
  return `chat-approval-notice-${approval.id}`;
}

/** "Needs approval", or "Expired" once a schedule expired the request. */
export function ApprovalBadge({ approval }: { readonly approval: AgentApprovalSchema }) {
  const { t } = useI18n();
  return isApprovalExpired(approval) ? (
    <Badge tone="neutral">{t("chat.approval.expired")}</Badge>
  ) : (
    <Badge tone="ochre">{t("chat.approval.pending")}</Badge>
  );
}

/** Why the card cannot be answered: a schedule expired it, or the thread is archived. */
export function ApprovalNotice({
  approval,
  archived,
}: {
  readonly approval: AgentApprovalSchema;
  readonly archived: boolean;
}) {
  const { t } = useI18n();
  const expired = expiredApprovalKey(approval);
  if (expired === null && !archived) {
    return null;
  }
  return (
    <p className="chat-approval__notice" role="status" id={approvalNoticeId(approval)}>
      {expired === null ? t("chat.approval.archived") : t(expired)}
    </p>
  );
}

/** The decision buttons' extra attributes while the card cannot be answered. */
export function blockedButtonProps(approval: AgentApprovalSchema, blocked: boolean) {
  if (!blocked) {
    return {};
  }
  return {
    "aria-disabled": true,
    "aria-describedby": isApprovalExpired(approval) ? approvalNoticeId(approval) : undefined,
  } as const;
}
