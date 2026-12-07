import type { ReactNode } from "react";

import { useAuth } from "../../auth/AuthProvider";
import { UserAvatar } from "../../component/UserAvatar";
import { useI18n } from "../../i18n";
import type { ChatFileView } from "../types";
import { ChatFile } from "./ChatFile";

interface UserMarginaliaProps {
  readonly text: string;
  readonly attachments?: readonly ChatFileView[];
  readonly createdAt?: string;
  readonly pending?: boolean;
  readonly action?: ReactNode;
  readonly copyAction?: ReactNode;
}

/** The user's turn: a compact author line and an ink speech bubble. */
export function UserMarginalia({
  text,
  attachments = [],
  createdAt,
  pending = false,
  action,
  copyAction,
}: UserMarginaliaProps) {
  const { user } = useAuth();
  const { t, formatRelative } = useI18n();
  const name = user?.display_name || user?.username || t("core.nav.owner");
  return (
    <article
      className={pending ? "chat-turn chat-turn--user is-pending" : "chat-turn chat-turn--user"}
    >
      <header className="chat-turn__author">
        <UserAvatar
          className="chat-turn__mark"
          userId={user?.user_id}
          version={user?.avatar_version}
          fallback={name.slice(0, 1).toUpperCase()}
        />
        <span>
          {pending ? t("chat.user.sending", { name }) : name}
        </span>
        {createdAt ? (
          <time dateTime={createdAt}>{formatRelative(createdAt)}</time>
        ) : (
          <span>{t("chat.user.now")}</span>
        )}
        {action}
      </header>
      {attachments.length > 0 ? (
        <div className="chat-turn__attachments">
          {attachments.map((file, index) => (
            <ChatFile
              // A message never names one file twice; legacy items have no id.
              key={file.fileId ?? `legacy-${index}`}
              file={file}
            />
          ))}
        </div>
      ) : null}
      {text.trim().length > 0 ? (
        <div className="chat-turn__bubble">{text}</div>
      ) : null}
      {copyAction ? (
        <div className="chat-turn__copy">{copyAction}</div>
      ) : null}
    </article>
  );
}
