/**
 * A summary search hit is one 256-character window of the summary. The card
 * shows that window and loads the whole summary only when the reader expands
 * it, so a results page never fetches summaries nobody opens.
 */

import { ApiError } from "../../../apis/fetch-client";

/** The stable backend code for a summary that does not exist for this account. */
const SUMMARY_GONE_CODE = "summary_not_found";

/** How many times a failed whole-summary fetch is retried automatically. */
const SUMMARY_AUTO_RETRIES = 1;

/** Only the summary itself being missing is final; any other failure can be retried. */
export function isSummaryGone(error: unknown): boolean {
  return error instanceof ApiError && error.status === 404 && error.code === SUMMARY_GONE_CODE;
}

/**
 * Query options for the whole summary: fetched only while the card is
 * expanded, and never retried once the summary is known to be gone.
 */
export function summaryQueryOptions(expanded: boolean): {
  query: { enabled: boolean; retry: (failureCount: number, error: unknown) => boolean };
} {
  return {
    query: {
      enabled: expanded,
      retry: (failureCount, error) =>
        !isSummaryGone(error) && failureCount < SUMMARY_AUTO_RETRIES,
    },
  };
}

/**
 * The text a summary card shows: the whole summary once it is expanded and
 * loaded, otherwise the hit's own window (also while the whole text loads).
 */
export function summaryCardText(
  window: string,
  whole: string | undefined,
  expanded: boolean,
): { text: string; isWhole: boolean } {
  if (expanded && whole !== undefined) {
    return { text: whole, isWhole: true };
  }
  return { text: window, isWhole: false };
}

/**
 * What an expanded card says about the whole summary: nothing while it is
 * collapsed or loaded, a loader while it first loads, a failure that tells a
 * missing summary apart from any other error (so the reader never mistakes
 * the window for the whole text), and `retrying` while a Retry runs, which
 * keeps the failure row and its button in place so focus is not lost.
 */
export type SummaryLoadState = "idle" | "loading" | "error" | "retrying" | "gone";

/** The parts of a React Query result the load state reads. */
export interface SummaryQueryView {
  readonly data: unknown;
  readonly isFetching: boolean;
  readonly error: unknown;
}

/**
 * The load state of the whole summary behind a card, from its query result
 * and whether the reader's Retry is still running. The flag is needed because
 * React Query clears `error` (back to `pending`) when a query without data
 * refetches, so the query alone cannot tell a retry from a first load.
 */
export function summaryLoadState(
  expanded: boolean,
  query: SummaryQueryView,
  retrying: boolean,
): SummaryLoadState {
  if (!expanded || query.data !== undefined) {
    return "idle";
  }
  if (retrying && query.isFetching) {
    return "retrying";
  }
  if (!query.error) {
    return "loading";
  }
  return isSummaryGone(query.error) ? "gone" : "error";
}
