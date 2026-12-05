/**
 * A chat file card points at one stored version by id. Root's storage cleanup
 * may remove old versions; the API then answers ``file_version_cleaned_up``
 * (from the owner's tombstone) and the card says so instead of offering a
 * retry that can never succeed. Any other not-found (a file the owner deleted
 * forever, say) keeps the ordinary "no longer available" text.
 */
export const CLEANED_UP_CODE = "file_version_cleaned_up";

export function isCleanedUpVersion(error: unknown): boolean {
  if (typeof error !== "object" || error === null) {
    return false;
  }
  return (error as { readonly code?: unknown }).code === CLEANED_UP_CODE;
}
