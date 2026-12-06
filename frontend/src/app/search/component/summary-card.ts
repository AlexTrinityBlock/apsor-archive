/**
 * A summary search hit is one 256-character window of the summary. The card
 * shows that window and loads the whole summary only when the reader expands
 * it, so a results page never fetches summaries nobody opens.
 */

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
