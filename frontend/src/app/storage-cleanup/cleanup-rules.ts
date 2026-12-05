/**
 * Pure rules for the root Storage cleanup page: form parsing, the request
 * built from a preview, run progress, and polling. Nothing here touches React.
 */

export type CleanupAction = "empty_basket" | "prune_versions";

/** The editable options of one cleanup panel. */
export interface CleanupForm {
  readonly userId: number | null;
  readonly olderThanDays: string;
  readonly keepVersions: string;
}

export const EMPTY_FORM: CleanupForm = {
  userId: null,
  olderThanDays: "0",
  keepVersions: "0",
};

export const MAX_OLDER_THAN_DAYS = 36500;
export const MAX_KEEP_VERSIONS = 1000;
/** How often an active run is polled for progress. */
export const RUN_POLL_MS = 2000;

/** A non-negative whole number within `max`, or `null` when the text is not one. */
export function parseCount(raw: string, max: number): number | null {
  const text = raw.trim();
  if (!/^\d{1,6}$/.test(text)) {
    return null;
  }
  const value = Number(text);
  return value <= max ? value : null;
}

/** The preview request for a panel, or `null` while a field is invalid. */
export function previewRequest(
  action: CleanupAction,
  form: CleanupForm,
): {
  action: CleanupAction;
  user_id: number | null;
  older_than_days: number;
  keep_versions: number;
} | null {
  const days = parseCount(form.olderThanDays, MAX_OLDER_THAN_DAYS);
  const keep =
    action === "prune_versions" ? parseCount(form.keepVersions, MAX_KEEP_VERSIONS) : 0;
  if (days === null || keep === null) {
    return null;
  }
  return {
    action,
    user_id: form.userId,
    older_than_days: days,
    keep_versions: keep,
  };
}

/** The fields a preview carries back into the run request. */
export interface PreviewOptions {
  readonly action: CleanupAction;
  readonly user_id?: number | null;
  readonly older_than_days: number;
  readonly keep_versions: number;
  readonly as_of: string;
  /** The previewed item total; the server refuses a run that would remove more. */
  readonly items: number;
}

/** The run request: exactly the previewed options plus the password and the confirmation. */
export function runRequest(preview: PreviewOptions, password: string) {
  return {
    action: preview.action,
    user_id: preview.user_id ?? null,
    older_than_days: preview.older_than_days,
    keep_versions: preview.keep_versions,
    as_of: preview.as_of,
    expected_items: preview.items,
    password,
    confirm: true as const,
  };
}

export type RunStatus = "queued" | "running" | "completed" | "failed";

export function isActiveStatus(status: RunStatus): boolean {
  return status === "queued" || status === "running";
}

/** Progress in whole percent; a run with nothing to do is complete. */
export function progressPercent(done: number, total: number): number {
  if (total <= 0) {
    return 100;
  }
  return Math.max(0, Math.min(100, Math.round((done / total) * 100)));
}

/** Accounts in a preview that would lose something, in preview order. */
export function affectedAccounts<T extends { readonly items: number }>(
  rows: readonly T[],
): T[] {
  return rows.filter((row) => row.items > 0);
}
