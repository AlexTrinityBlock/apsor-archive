import type { DirectoryAccountSchema } from "../../generated-apis-types/schemas";

/** The backend rejects shorter directory queries (`invalid_directory_query`). */
export const MIN_USER_QUERY_LENGTH = 2;
export const USER_SEARCH_PAGE_SIZE = 10;
export const USER_SEARCH_DEBOUNCE_MS = 250;

export type UserSearchPhase = "idle" | "short" | "loading" | "error" | "empty" | "results";

/** Whether a (debounced) query is long enough to send. */
export function isSearchableQuery(query: string): boolean {
  return query.trim().length >= MIN_USER_QUERY_LENGTH;
}

/**
 * What the picker shows. `typed` is the live input, `debounced` the value the
 * request uses; a mismatch means a request is about to start.
 */
export function userSearchPhase(input: {
  readonly typed: string;
  readonly debounced: string;
  readonly fetching: boolean;
  readonly failed: boolean;
  readonly resultCount: number;
}): UserSearchPhase {
  const typed = input.typed.trim();
  if (typed.length === 0) {
    return "idle";
  }
  if (typed.length < MIN_USER_QUERY_LENGTH) {
    return "short";
  }
  if (input.failed) {
    return "error";
  }
  if (input.fetching || typed !== input.debounced.trim()) {
    return "loading";
  }
  return input.resultCount === 0 ? "empty" : "results";
}

/** Drop accounts that already have the item, keeping server order. */
export function selectableAccounts(
  accounts: readonly DirectoryAccountSchema[],
  excludedUserIds: ReadonlySet<number>,
): DirectoryAccountSchema[] {
  return accounts.filter((account) => !excludedUserIds.has(account.user_id));
}

/** Visible label: display name with the username, or the username alone. */
export function accountLabel(account: {
  readonly username: string;
  readonly display_name?: string | null;
}): string {
  const display = account.display_name?.trim();
  return display && display !== account.username
    ? `${display} (@${account.username})`
    : `@${account.username}`;
}
