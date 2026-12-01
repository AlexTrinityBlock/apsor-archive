/**
 * Compaction budget bounds and split, mirroring the backend
 * (`split_compaction_budget` and the `agent_config` CHECKs).
 *
 * One compaction entry has a total character budget; a share of it (percent)
 * keeps the latest user request word for word, and the remainder is split
 * one third to the list of earlier requests and two thirds to the summary.
 */
export const COMPACTION_BUDGET_MIN = 8000;
export const COMPACTION_BUDGET_MAX = 40000;
export const COMPACTION_BUDGET_STEP = 1000;
export const COMPACTION_SHARE_MIN = 10;
export const COMPACTION_SHARE_MAX = 70;
export const COMPACTION_SHARE_STEP = 1;

/** Character caps derived from one budget and share; they add up to the budget. */
export interface CompactionBudgetSplit {
  readonly latest: number;
  readonly requests: number;
  readonly summary: number;
}

/** Split `budget` characters exactly the way the backend does. */
export function splitCompactionBudget(
  budget: number,
  sharePercent: number,
): CompactionBudgetSplit {
  const latest = Math.floor((budget * sharePercent) / 100);
  const remainder = budget - latest;
  const requests = Math.floor(remainder / 3);
  return { latest, requests, summary: remainder - requests };
}
