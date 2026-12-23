import type { Translate, TranslationKey } from "../i18n";
import type { ResourceMeta } from "./types";

/**
 * Gmail and Google Calendar tools (archive-tools-v44) and Google Contacts
 * tools (archive-tools-v47) read as plain actions.
 */
const GOOGLE_TOOL_LABELS: Readonly<Record<string, TranslationKey>> = {
  gmail_search: "chat.googleStep.gmail_search",
  gmail_read: "chat.googleStep.gmail_read",
  gmail_draft: "chat.googleStep.gmail_draft",
  gmail_send: "chat.googleStep.gmail_send",
  gmail_modify: "chat.googleStep.gmail_modify",
  gmail_trash: "chat.googleStep.gmail_trash",
  calendar_list_events: "chat.googleStep.calendar_list_events",
  calendar_create_event: "chat.googleStep.calendar_create_event",
  calendar_update_event: "chat.googleStep.calendar_update_event",
  calendar_delete_event: "chat.googleStep.calendar_delete_event",
  contacts_search: "chat.googleStep.contacts_search",
  contacts_list: "chat.googleStep.contacts_list",
  contacts_read: "chat.googleStep.contacts_read",
  contacts_create: "chat.googleStep.contacts_create",
  contacts_update: "chat.googleStep.contacts_update",
  contacts_delete: "chat.googleStep.contacts_delete",
};

/** `manage_schedule` (archive-tools-v45) reads as its action. */
const SCHEDULE_ACTION_LABELS: Readonly<Record<string, TranslationKey>> = {
  list: "chat.scheduleStep.list",
  get: "chat.scheduleStep.get",
  create: "chat.scheduleStep.create",
  update: "chat.scheduleStep.update",
  delete: "chat.scheduleStep.delete",
};

/**
 * The heading for a tool step in the transcript.
 *
 * Most tools keep their technical name. `trash` reads as "Paper basket",
 * `move_file_directory` as "Move", `download_url` as "Download", `run_code`,
 * `search_tools`, and `get_tools` as plain phrases, the Gmail and Google
 * Calendar tools as plain actions ("Search Gmail"), `manage_schedule` as its
 * action ("Create schedule"; `args` are the call's arguments), and
 * `present_resource` is the other exception:
 * its raw name says nothing about the file or memory the reader just received,
 * so the heading names the presented resource instead.
 */
export function toolStepLabel(
  tool: string | null,
  resourceType: ResourceMeta["resourceType"] | null,
  t: Translate,
  args?: Readonly<Record<string, unknown>> | null,
): string {
  if (tool === "present_resource") {
    if (resourceType === "memory") {
      return t("chat.resource.presentedMemory");
    }
    if (resourceType === "file") {
      return t("chat.resource.presentedFile");
    }
  }
  if (tool === "trash") {
    return t("chat.trashStep.label");
  }
  if (tool === "move_file_directory") {
    return t("chat.moveStep.label");
  }
  if (tool === "download_url") {
    return t("chat.urlDownload.label");
  }
  if (tool === "run_code") {
    return t("chat.runCode.label");
  }
  if (tool === "search_tools") {
    return t("chat.toolSearch.searchLabel");
  }
  if (tool === "get_tools") {
    return t("chat.toolSearch.getLabel");
  }
  if (tool === "manage_schedule") {
    const action = typeof args?.action === "string" ? args.action : "list";
    return t(SCHEDULE_ACTION_LABELS[action] ?? "chat.scheduleStep.list");
  }
  if (tool !== null && Object.hasOwn(GOOGLE_TOOL_LABELS, tool)) {
    return t(GOOGLE_TOOL_LABELS[tool]);
  }
  return tool ?? t("chat.tool.resultFallback");
}
