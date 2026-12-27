/**
 * Pure rules that keep an open Chat page in step with work the browser did
 * not start: a schedule's firing, a "Run now", or a wake-up.
 *
 * The page polls two cheap reads while it is visible (React Query pauses a
 * `refetchInterval` while the tab is hidden): the conversation's active run,
 * so a headless run is attached within seconds, and the conversation list,
 * so a new conversation and the unread marker appear without a refresh. A
 * list row that is newer than the open conversation's detail refetches the
 * detail, which shows the run's divider entry and its stored replies even
 * when the run finished between two active-run polls.
 */

/** How often an idle chat page looks for a headless run on its conversation. */
export const ACTIVE_RUN_POLL_MS = 4000;
/** How often the conversation list is refreshed while the page is visible. */
export const CONVERSATION_LIST_POLL_MS = 10_000;

/** Whether the page should poll the open conversation for a headless run. */
export function activeRunPollEnabled(input: {
  readonly conversationId: number | null;
  /** A turn is streaming or a run is already attached. */
  readonly streaming: boolean;
  readonly archived: boolean;
}): boolean {
  return input.conversationId !== null && !input.streaming && !input.archived;
}

export interface ConversationStamps {
  readonly id: number;
  readonly last_entry_at: string | null;
  readonly background_activity_at?: string | null;
}

function stampTime(value: string | null | undefined): number {
  if (value === null || value === undefined) {
    return Number.NEGATIVE_INFINITY;
  }
  const time = Date.parse(value);
  return Number.isNaN(time) ? Number.NEGATIVE_INFINITY : time;
}

/**
 * The list row's activity stamp when it is newer than the loaded detail of
 * the same conversation, or null when the detail is current. The caller
 * refetches the detail once per distinct stamp, so a detail that never
 * catches up cannot cause a refetch loop.
 */
export function staleDetailStamp(
  row: ConversationStamps | null | undefined,
  detail: ConversationStamps | null | undefined,
): string | null {
  if (!row || !detail || row.id !== detail.id) {
    return null;
  }
  const newer =
    stampTime(row.last_entry_at) > stampTime(detail.last_entry_at) ||
    stampTime(row.background_activity_at) > stampTime(detail.background_activity_at);
  return newer
    ? `${row.id}|${row.last_entry_at ?? ""}|${row.background_activity_at ?? ""}`
    : null;
}

/**
 * Whether the polled active run changed in a way the stored thread should
 * show: a run appeared, ended, or was replaced. `undefined` is "not polled
 * yet", which is never a change.
 */
export function activeRunChanged(
  previous: number | null | undefined,
  next: number | null | undefined,
): boolean {
  return previous !== undefined && next !== undefined && previous !== next;
}

/**
 * Whether the open conversation was on the previous polled active list and
 * is missing from the next one: it was archived or deleted elsewhere (or
 * here). `undefined` is "not polled yet", which is never a change.
 */
export function leftActiveList(
  conversationId: number,
  previous: readonly { readonly id: number }[] | undefined,
  next: readonly { readonly id: number }[] | undefined,
): boolean {
  if (previous === undefined || next === undefined) {
    return false;
  }
  return (
    previous.some((row) => row.id === conversationId) &&
    !next.some((row) => row.id === conversationId)
  );
}
