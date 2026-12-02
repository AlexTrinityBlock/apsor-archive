import { useState } from "react";

import { avatarSource } from "./user-avatar";
import "./UserAvatar.css";

interface UserAvatarProps {
  readonly userId: number | null | undefined;
  readonly version: string | null | undefined;
  /** Initials shown when the account has no avatar or it fails to load. */
  readonly fallback: string;
  /** The caller's existing mark class, so size and shape stay the page's. */
  readonly className: string;
}

/**
 * An account's avatar inside the caller's mark box, falling back to initials.
 * The mark is decorative: the account name is always rendered next to it.
 */
export function UserAvatar({ userId, version, fallback, className }: UserAvatarProps) {
  const src = avatarSource(userId, version);
  const [failedSrc, setFailedSrc] = useState<string | null>(null);
  const showImage = src !== null && failedSrc !== src;
  return (
    <span
      className={showImage ? `${className} user-avatar--image` : className}
      aria-hidden="true"
    >
      {showImage ? (
        <img
          className="user-avatar__img"
          src={src}
          alt=""
          decoding="async"
          draggable={false}
          onError={() => setFailedSrc(src)}
        />
      ) : (
        fallback
      )}
    </span>
  );
}
