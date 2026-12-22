/**
 * Approval previews of the agent's Gmail, Google Calendar, and Google Contacts
 * actions (`preview.mode === "google_action"`, archive-tools-v44; contacts
 * since archive-tools-v47).
 *
 * Sending mail, moving a message to Trash, creating, changing, or deleting a
 * calendar event, and creating, changing, or deleting a contact always wait
 * for the person. The backend fills the preview from the tool arguments and,
 * when Google answers, adds what Google holds now: the saved `draft`, the
 * `original` message of a reply or forward, the `message` to trash, or the
 * `current` event or contact. Every value is mail, calendar, or contact
 * content written by people and is shown verbatim, never translated.
 *
 * A send's `inline_images` (archive-tools-v48) list the pictures its HTML
 * embeds, as ids and metadata only: a library file (shown through its owner
 * thumbnail) or the speaker's avatar (a preset librarian's portrait, a custom
 * companion's frame, or the archive's default avatar), each with the size it
 * has after compression. From archive-tools-v49 the person's own profile
 * picture (`kind: "user_avatar"`) may be embedded too; an account without
 * one carries `fallback: "name"`, and the mail shows the name as text.
 */
import { avatarSource } from "../component/user-avatar";
import { getGetCompanionFrameUrl } from "../generated-apis-types/companions/companions";
import { getGetFileThumbnailUrl } from "../generated-apis-types/files/files";
import type { AgentApprovalSchema } from "../generated-apis-types/schemas";
import { isRecord, numberValue, stringValue, type JsonRecord } from "./types";

export const GOOGLE_ACTIONS = [
  "gmail_send",
  "gmail_trash",
  "calendar_create_event",
  "calendar_update_event",
  "calendar_delete_event",
  "contacts_create",
  "contacts_update",
  "contacts_delete",
] as const;
export type GoogleAction = (typeof GOOGLE_ACTIONS)[number];

export type SendMode = "new" | "reply" | "forward" | "draft";

export interface MailSummary {
  readonly from: string | null;
  readonly to: string | null;
  readonly subject: string | null;
  readonly date: string | null;
  readonly snippet: string | null;
}

export interface MailDraft {
  readonly to: string | null;
  readonly cc: string | null;
  readonly subject: string | null;
  readonly body: string | null;
}

export interface EventFields {
  readonly summary: string | null;
  readonly start: string | null;
  readonly end: string | null;
  readonly allDay: boolean;
  readonly location: string | null;
  readonly description: string | null;
  readonly attendees: readonly string[];
  readonly timeZone: string | null;
}

/** The archive's default avatar, as the SPA serves it. */
export const DEFAULT_AVATAR_URL = "/icon-512.png";

export interface InlineImage {
  readonly kind: "file" | "avatar" | "user_avatar";
  /** The `archive:` source the HTML names it by, when the preview carries it. */
  readonly placeholder: string | null;
  /**
   * The file name, the speaking librarian's name ("" for the default avatar),
   * or, for a person without a profile picture, the name shown instead ("" otherwise).
   */
  readonly name: string;
  /** No picture: the mail shows `name` as text in place of the image. */
  readonly nameFallback: boolean;
  /** Where the card loads a preview of the picture; null when none can be shown. */
  readonly previewUrl: string | null;
  readonly mimeType: string;
  readonly width: number | null;
  readonly height: number | null;
  readonly sizeBytes: number;
}

export interface SendPreview {
  readonly kind: "send";
  readonly mode: SendMode;
  readonly to: readonly string[];
  readonly cc: readonly string[];
  readonly subject: string | null;
  readonly body: string;
  /** The body is HTML: the card renders it in a sandboxed frame. */
  readonly html: boolean;
  readonly bodyChars: number;
  readonly bodyTruncated: boolean;
  readonly draft: MailDraft | null;
  readonly original: MailSummary | null;
  /** The pictures the HTML embeds, in order of first use. */
  readonly inlineImages: readonly InlineImage[];
  /** Their total size after compression. */
  readonly inlineBytes: number;
}

export interface TrashPreview {
  readonly kind: "trash";
  readonly messageId: string | null;
  readonly message: MailSummary | null;
}

export interface EventPreview {
  readonly kind: "event";
  readonly action: "create" | "update" | "delete";
  readonly calendarId: string;
  readonly eventId: string | null;
  /** The fields the agent sets (create) or changes (update). */
  readonly changes: EventFields;
  /** The event as Google holds it now (update and delete only). */
  readonly current: EventFields | null;
}

export interface ContactFields {
  readonly displayName: string | null;
  readonly givenName: string | null;
  readonly familyName: string | null;
  readonly emails: readonly string[];
  readonly phones: readonly string[];
  readonly organization: string | null;
  readonly notes: string | null;
}

export interface ContactPreview {
  readonly kind: "contact";
  readonly action: "create" | "update" | "delete";
  readonly resourceName: string | null;
  /** The fields the agent sets (create) or changes (update). */
  readonly changes: ContactFields;
  /** The contact as Google holds it now (update and delete only). */
  readonly current: ContactFields | null;
}

export interface GooglePreview {
  readonly action: string;
  readonly risk: string | null;
  /** Google could not be asked for the current state; only arguments show. */
  readonly incomplete: boolean;
  readonly detail: SendPreview | TrashPreview | EventPreview | ContactPreview | null;
}

function previewOf(approval: AgentApprovalSchema): JsonRecord {
  return isRecord(approval.preview) ? approval.preview : {};
}

function strings(value: unknown): string[] {
  if (typeof value === "string") {
    return value.trim() ? [value] : [];
  }
  return Array.isArray(value)
    ? value.flatMap((item) => (typeof item === "string" && item.trim() ? [item] : []))
    : [];
}

function text(value: unknown): string | null {
  return typeof value === "string" && value.length > 0 ? value : null;
}

function joined(value: unknown): string | null {
  const items = strings(value);
  return items.length > 0 ? items.join(", ") : null;
}

export function isGoogleApproval(approval: AgentApprovalSchema): boolean {
  return stringValue(previewOf(approval).mode) === "google_action";
}

function readSendMode(value: unknown): SendMode {
  return value === "reply" || value === "forward" || value === "draft" ? value : "new";
}

function readSummary(value: unknown): MailSummary | null {
  if (!isRecord(value)) return null;
  return {
    from: text(value.from),
    to: text(value.to),
    subject: text(value.subject),
    date: text(value.date),
    snippet: text(value.snippet),
  };
}

function readDraft(value: unknown): MailDraft | null {
  if (!isRecord(value)) return null;
  return {
    to: joined(value.to),
    cc: joined(value.cc),
    subject: text(value.subject),
    body: text(value.body),
  };
}

function avatarUrl(value: JsonRecord): string | null {
  const source = stringValue(value.source);
  if (source === "preset") {
    const preset = stringValue(value.preset_id);
    return preset && /^[a-z0-9][a-z0-9-]*$/.test(preset)
      ? `/companions/${preset}/portrait.avif`
      : null;
  }
  if (source === "custom") {
    const companionId = numberValue(value.companion_id);
    const frameId = numberValue(value.frame_id);
    if (companionId === null || frameId === null) return null;
    return getGetCompanionFrameUrl(companionId, frameId, { v: stringValue(value.version) });
  }
  return DEFAULT_AVATAR_URL;
}

const INLINE_KINDS: ReadonlySet<unknown> = new Set(["file", "avatar", "user_avatar"]);

function readInlineImage(value: unknown): InlineImage | null {
  if (!isRecord(value) || !INLINE_KINDS.has(value.kind)) return null;
  const kind = value.kind as InlineImage["kind"];
  const nameFallback = kind === "user_avatar" && value.fallback === "name";
  let previewUrl: string | null = null;
  if (kind === "avatar") {
    previewUrl = avatarUrl(value);
  } else if (kind === "user_avatar") {
    previewUrl = nameFallback
      ? null
      : avatarSource(numberValue(value.user_id), stringValue(value.version));
  } else {
    const fileId = numberValue(value.file_id);
    previewUrl = fileId === null ? null : getGetFileThumbnailUrl(fileId);
  }
  return {
    kind,
    placeholder: text(value.placeholder),
    name: (kind === "file" ? text(value.file_name) : text(value.name)) ?? "",
    nameFallback,
    previewUrl,
    mimeType: text(value.mime_type) ?? "",
    width: numberValue(value.width),
    height: numberValue(value.height),
    sizeBytes: numberValue(value.size_bytes) ?? 0,
  };
}

/** Every `src` attribute: its prefix, then its value with any quotes. */
const SRC_ATTRIBUTE = /(\bsrc\s*=\s*)("[^"]*"|'[^']*'|[^\s"'>]+)/gi;

function unquoted(value: string): string {
  const first = value.charAt(0);
  return (first === '"' || first === "'") && value.endsWith(first) ? value.slice(1, -1) : value;
}

/**
 * The HTML body with each `src` that is exactly a known placeholder replaced
 * by its loaded picture (a `data:` URL, the only image source the sandboxed
 * preview frame admits). Unknown placeholders and every other source are left
 * as they are; an unquoted value keeps a self-closing slash after it.
 */
export function withInlineSources(html: string, sources: ReadonlyMap<string, string>): string {
  if (sources.size === 0) return html;
  return html.replace(SRC_ATTRIBUTE, (match, prefix: string, value: string) => {
    const name = unquoted(value);
    const closing = name === value && name.endsWith("/") ? "/" : "";
    const source = sources.get(closing ? name.slice(0, -1) : name);
    return source === undefined ? match : `${prefix}"${source}"${closing}`;
  });
}

/** Where the `<img>` start tag at `start` ends; quoted values may hold `>`. */
function tagEnd(html: string, start: number): number {
  let quote = "";
  for (let index = start; index < html.length; index += 1) {
    const char = html.charAt(index);
    if (quote) {
      if (char === quote) quote = "";
    } else if (char === '"' || char === "'") {
      quote = char;
    } else if (char === ">") {
      return index + 1;
    }
  }
  return -1;
}

/** Each `<img` start tag of the HTML, replaced by what `swap` returns for it. */
function replaceImgTags(html: string, swap: (tag: string) => string): string {
  const lower = html.toLowerCase();
  let output = "";
  let from = 0;
  for (let start = lower.indexOf("<img", 0); start !== -1; start = lower.indexOf("<img", from)) {
    const next = lower.charAt(start + 4);
    const end = /[\s/>]/.test(next) ? tagEnd(html, start) : -1;
    if (end === -1) {
      output += html.slice(from, start + 4);
      from = start + 4;
      continue;
    }
    output += html.slice(from, start) + swap(html.slice(start, end));
    from = end;
  }
  return output + html.slice(from);
}
const IMG_SRC = /\bsrc\s*=\s*("[^"]*"|'[^']*'|[^\s"'>]+)/gi;

function escapeHtml(value: string): string {
  return value
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#x27;");
}

/**
 * The HTML body with every `<img>` whose only `src` is a placeholder that has
 * no picture replaced by that name as bold, escaped text, exactly as the sent
 * mail shows it (archive-tools-v49: a person without a profile picture).
 */
export function withFallbackNames(html: string, names: ReadonlyMap<string, string>): string {
  if (names.size === 0) return html;
  return replaceImgTags(html, (tag) => {
    const sources = [...tag.matchAll(IMG_SRC)].map((match) => {
      const raw = match[1] ?? "";
      const value = unquoted(raw);
      // An unquoted value may run into a self-closing slash.
      return (value === raw && value.endsWith("/") ? value.slice(0, -1) : value).trim();
    });
    const name = sources.length === 1 ? names.get(sources[0] ?? "") : undefined;
    return name === undefined ? tag : `<span style="font-weight:600">${escapeHtml(name)}</span>`;
  });
}

/** A transparent 1×1 GIF: what a picture shows while it loads or if it fails. */
export const BLANK_IMAGE =
  "data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7";

/**
 * The preview's picture for every placeholder: the loaded one when there is
 * one, otherwise a blank that keeps the img's size, so a picture still
 * loading (or one that failed) never shows as a broken image.
 */
export function previewSources(
  images: readonly InlineImage[],
  loaded: ReadonlyMap<string, string> | null,
): ReadonlyMap<string, string> {
  const sources = new Map<string, string>();
  for (const image of images) {
    if (image.placeholder) {
      sources.set(image.placeholder, loaded?.get(image.placeholder) ?? BLANK_IMAGE);
    }
  }
  return sources;
}

/** The placeholders an HTML preview shows as a name, keyed by placeholder. */
export function fallbackNames(images: readonly InlineImage[]): ReadonlyMap<string, string> {
  return new Map(
    images.flatMap((image) =>
      image.nameFallback && image.placeholder ? [[image.placeholder, image.name] as const] : [],
    ),
  );
}

function readInlineImages(value: unknown): InlineImage[] {
  return Array.isArray(value)
    ? value.flatMap((item) => {
        const image = readInlineImage(item);
        return image ? [image] : [];
      })
    : [];
}

function readEvent(value: unknown): EventFields | null {
  if (!isRecord(value)) return null;
  return {
    summary: text(value.summary),
    start: text(value.start),
    end: text(value.end),
    allDay: value.all_day === true,
    location: text(value.location),
    description: text(value.description),
    attendees: strings(value.attendees),
    timeZone: text(value.time_zone),
  };
}

const EMPTY_EVENT: EventFields = {
  summary: null,
  start: null,
  end: null,
  allDay: false,
  location: null,
  description: null,
  attendees: [],
  timeZone: null,
};

function readContact(value: unknown): ContactFields | null {
  if (!isRecord(value)) return null;
  return {
    displayName: text(value.display_name),
    givenName: text(value.given_name),
    familyName: text(value.family_name),
    emails: strings(value.emails),
    phones: strings(value.phones),
    organization: text(value.organization),
    notes: text(value.notes),
  };
}

const EMPTY_CONTACT: ContactFields = {
  displayName: null,
  givenName: null,
  familyName: null,
  emails: [],
  phones: [],
  organization: null,
  notes: null,
};

function contactAction(action: string): ContactPreview["action"] {
  if (action === "contacts_update") return "update";
  if (action === "contacts_delete") return "delete";
  return "create";
}

function eventAction(action: string): EventPreview["action"] {
  if (action === "calendar_update_event") return "update";
  if (action === "calendar_delete_event") return "delete";
  return "create";
}

/** Read one Google approval's preview into the shape its card draws. */
export function readGooglePreview(approval: AgentApprovalSchema): GooglePreview {
  const preview = previewOf(approval);
  const action = stringValue(preview.action) ?? approval.tool_name;
  let detail: GooglePreview["detail"] = null;
  if (action === "gmail_send") {
    const body = typeof preview.body === "string" ? preview.body : "";
    const inlineImages = readInlineImages(preview.inline_images);
    detail = {
      kind: "send",
      mode: readSendMode(preview.send_mode),
      to: strings(preview.to),
      cc: strings(preview.cc),
      subject: text(preview.subject),
      body,
      html: preview.html === true,
      bodyChars: numberValue(preview.body_chars) ?? body.length,
      bodyTruncated: preview.body_truncated === true,
      draft: readDraft(preview.draft),
      original: readSummary(preview.original),
      inlineImages,
      inlineBytes:
        numberValue(preview.inline_bytes) ??
        inlineImages.reduce((total, image) => total + image.sizeBytes, 0),
    };
  } else if (action === "gmail_trash") {
    detail = {
      kind: "trash",
      messageId: text(preview.message_id),
      message: readSummary(preview.message),
    };
  } else if (action.startsWith("contacts_")) {
    detail = {
      kind: "contact",
      action: contactAction(action),
      resourceName: text(preview.resource_name),
      changes: readContact(preview.changes) ?? EMPTY_CONTACT,
      current: readContact(preview.current),
    };
  } else if (action.startsWith("calendar_")) {
    detail = {
      kind: "event",
      action: eventAction(action),
      calendarId: text(preview.calendar_id) ?? "primary",
      eventId: text(preview.event_id),
      changes: readEvent(preview.changes) ?? EMPTY_EVENT,
      current: readEvent(preview.current),
    };
  }
  return {
    action,
    risk: stringValue(preview.risk),
    incomplete: preview.preview_incomplete === true,
    detail,
  };
}

export type EventField = "summary" | "time" | "location" | "attendees" | "description";

export interface EventRow {
  readonly field: EventField;
  readonly current: string | null;
  readonly next: string | null;
  readonly changed: boolean;
}

/** A start–end range on one line; either side may be missing. */
export function timeRange(fields: EventFields): string | null {
  if (fields.start && fields.end && fields.start !== fields.end) {
    return `${fields.start} – ${fields.end}`;
  }
  return fields.start ?? fields.end;
}

function attendees(fields: EventFields): string | null {
  return fields.attendees.length > 0 ? fields.attendees.join(", ") : null;
}

/**
 * The "current vs new" rows of an update: every field the agent changes,
 * with what Google holds now beside it. A create shows only the new column,
 * a delete only the current one; unchanged fields of an update are kept so
 * the person still recognizes the event.
 */
export function eventRows(preview: EventPreview): EventRow[] {
  const read: Record<EventField, (fields: EventFields) => string | null> = {
    summary: (fields) => fields.summary,
    time: (fields) => {
      const range = timeRange(fields);
      return range && fields.timeZone ? `${range} (${fields.timeZone})` : range;
    },
    location: (fields) => fields.location,
    attendees,
    description: (fields) => fields.description,
  };
  const order: EventField[] = ["summary", "time", "location", "attendees", "description"];
  return order.flatMap((field) => {
    const current = preview.current ? read[field](preview.current) : null;
    const proposed = preview.action === "delete" ? null : read[field](preview.changes);
    if (current === null && proposed === null) {
      return [];
    }
    const changed = preview.action === "update" && proposed !== null && proposed !== current;
    // An update leaves a field it does not name as it is.
    const next = preview.action === "update" && proposed === null ? current : proposed;
    return [{ field, current, next, changed }];
  });
}

export type ContactField = "name" | "emails" | "phones" | "organization" | "notes";

export interface ContactRow {
  readonly field: ContactField;
  readonly current: string | null;
  readonly next: string | null;
  readonly changed: boolean;
}

function fullName(given: string | null, family: string | null): string | null {
  const name = [given, family].filter((part): part is string => part !== null).join(" ");
  return name.length > 0 ? name : null;
}

function listed(values: readonly string[]): string | null {
  return values.length > 0 ? values.join(", ") : null;
}

/**
 * The rows of a contact card, in the same "current vs new" shape as
 * `eventRows`. An update that sets only one part of the name keeps the other
 * part as Google holds it, exactly as the backend sends it.
 */
export function contactRows(preview: ContactPreview): ContactRow[] {
  const current = preview.current;
  const changes = preview.changes;
  const currentName = current
    ? (fullName(current.givenName, current.familyName) ?? current.displayName)
    : null;
  let proposedName: string | null = null;
  if (changes.givenName !== null || changes.familyName !== null) {
    proposedName =
      preview.action === "update"
        ? fullName(changes.givenName ?? current?.givenName ?? null, changes.familyName ?? current?.familyName ?? null)
        : fullName(changes.givenName, changes.familyName);
  }
  const values: Record<ContactField, readonly [string | null, string | null]> = {
    name: [currentName, proposedName],
    emails: [current ? listed(current.emails) : null, listed(changes.emails)],
    phones: [current ? listed(current.phones) : null, listed(changes.phones)],
    organization: [current?.organization ?? null, changes.organization],
    notes: [current?.notes ?? null, changes.notes],
  };
  const order: ContactField[] = ["name", "emails", "phones", "organization", "notes"];
  return order.flatMap((field) => {
    const [now, asked] = values[field];
    const proposed = preview.action === "delete" ? null : asked;
    if (now === null && proposed === null) {
      return [];
    }
    const changed = preview.action === "update" && proposed !== null && proposed !== now;
    const next = preview.action === "update" && proposed === null ? now : proposed;
    return [{ field, current: now, next, changed }];
  });
}
