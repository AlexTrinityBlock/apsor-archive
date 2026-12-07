/**
 * A summary search hit is one 256-character window of the summary. The card
 * shows that window and loads the whole summary only when the reader expands
 * it, so a results page never fetches summaries nobody opens.
 */

import { ApiError } from "../../../apis/fetch-client";

/** Query options for the whole summary: fetched only while the card is expanded. */
export function summaryQueryOptions(expanded: boolean): { query: { enabled: boolean } } {
  return { query: { enabled: expanded } };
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

/** The stable backend code for a summary that does not exist for this account. */
const SUMMARY_GONE_CODE = "summary_not_found";

/**
 * What an expanded card says about the whole summary: nothing while it is
 * collapsed or loaded, a loader while it loads (a retry after a failure
 * included), and a failure that tells a missing summary apart from any other
 * error, so the reader never mistakes the window for the whole text.
 */
export type SummaryLoadState = "idle" | "loading" | "error" | "gone";

/** Only the summary itself being missing is final; any other failure can be retried. */
export function isSummaryGone(error: unknown): boolean {
  return error instanceof ApiError && error.status === 404 && error.code === SUMMARY_GONE_CODE;
}

/** The load state of the whole summary behind a card. */
export function summaryLoadState(
  expanded: boolean,
  query: { readonly hasData: boolean; readonly isFetching: boolean; readonly error: unknown },
): SummaryLoadState {
  if (!expanded || query.hasData) {
    return "idle";
  }
  if (query.isFetching || !query.error) {
    return "loading";
  }
  return isSummaryGone(query.error) ? "gone" : "error";
}
