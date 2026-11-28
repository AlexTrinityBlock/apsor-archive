/**
 * Where pending approvals sit relative to the live turn.
 *
 * While a run streams, its user message and its steps render in the live turn
 * below the persisted transcript. An approval requested by that same run (for
 * example a pending `save_memory`) belongs to that turn, so it must follow the
 * live turn rather than precede its user message. Approvals left by an earlier
 * run stay ahead of the live turn, where they already were in the transcript.
 */
import type { AgentApprovalSchema } from "../generated-apis-types/schemas";

export interface LiveApprovalSplit {
  /** Approvals from earlier runs, rendered before the live turn. */
  readonly before: readonly AgentApprovalSchema[];
  /** Approvals requested by the live run, rendered after the live turn. */
  readonly after: readonly AgentApprovalSchema[];
}

/**
 * Split pending approvals around the live run.
 *
 * With no live run every approval trails the persisted transcript, so all of
 * them are `after`. A live run whose id is not known yet owns no approval.
 */
export function splitLiveApprovals(
  approvals: readonly AgentApprovalSchema[],
  live: { readonly runId: number | null } | null,
): LiveApprovalSplit {
  if (live === null) {
    return { before: [], after: approvals };
  }
  const before: AgentApprovalSchema[] = [];
  const after: AgentApprovalSchema[] = [];
  for (const approval of approvals) {
    if (live.runId !== null && approval.run_id === live.runId) {
      after.push(approval);
    } else {
      before.push(approval);
    }
  }
  return { before, after };
}
