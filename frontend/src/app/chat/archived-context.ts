/**
 * Whether the conversation being read is archived (read-only). Tool step
 * cards that offer an action on live work, such as Cancel on a download, read
 * it instead of threading a prop through every transcript renderer.
 */
import { createContext, useContext } from "react";

export const ChatArchivedContext = createContext(false);

/** True inside an archived conversation; false outside a chat. */
export function useChatArchived(): boolean {
  return useContext(ChatArchivedContext);
}
