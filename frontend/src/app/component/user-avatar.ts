import { getGetUserAvatarUrl } from "../generated-apis-types";

/**
 * The same-origin avatar URL for an account, or `null` when it has none.
 * The version is the content-hash prefix the server returns, so a new avatar
 * always gets a new URL and the old one can stay cached as immutable.
 */
export function avatarSource(
  userId: number | null | undefined,
  version: string | null | undefined,
): string | null {
  if (userId === null || userId === undefined || !version) {
    return null;
  }
  return getGetUserAvatarUrl(userId, { v: version });
}
