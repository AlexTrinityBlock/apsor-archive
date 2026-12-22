import type { ReactNode } from "react";

import { Button } from "../../component/Button";
import { Icon, type IconName } from "../../component/Icon";
import { useI18n, type TranslationKey } from "../../i18n";
import { SandboxedFrame } from "../../viewer/component/SandboxedFrame";
import type { AgentApprovalSchema } from "../../generated-apis-types/schemas";
import {
  contactRows,
  eventRows,
  readGooglePreview,
  type ContactField,
  type ContactPreview,
  type EventField,
  type EventPreview,
  type InlineImage,
  type MailSummary,
  type SendPreview,
  type TrashPreview,
  fallbackNames,
  previewSources,
  withFallbackNames,
  withInlineSources,
} from "../google-approval";
import { useInlineImageSources } from "./useInlineImageSources";
import {
  ApprovalBadge,
  ApprovalNotice,
  blockedButtonProps,
  isApprovalExpired,
} from "./ApprovalState";

interface GoogleApprovalCardProps {
  readonly approval: AgentApprovalSchema;
  readonly disabled: boolean;
  readonly archived: boolean;
  readonly onResolve: (decision: "approve" | "reject") => void;
}

interface ActionCopy {
  readonly icon: IconName;
  readonly eyebrow: TranslationKey;
  readonly title: TranslationKey;
  readonly approve: TranslationKey;
  readonly risk: TranslationKey;
}

const ACTION_COPY: Readonly<Record<string, ActionCopy>> = {
  gmail_send: {
    icon: "send",
    eyebrow: "chat.approval.google.gmail",
    title: "chat.approval.google.sendTitle",
    approve: "chat.approval.google.approveSend",
    risk: "chat.approval.google.riskSend",
  },
  gmail_trash: {
    icon: "trash",
    eyebrow: "chat.approval.google.gmail",
    title: "chat.approval.google.trashTitle",
    approve: "chat.approval.google.approveTrash",
    risk: "chat.approval.google.riskTrash",
  },
  calendar_create_event: {
    icon: "clock",
    eyebrow: "chat.approval.google.calendar",
    title: "chat.approval.google.createTitle",
    approve: "chat.approval.google.approveCreate",
    risk: "chat.approval.google.riskCreate",
  },
  calendar_update_event: {
    icon: "clock",
    eyebrow: "chat.approval.google.calendar",
    title: "chat.approval.google.updateTitle",
    approve: "chat.approval.google.approveUpdate",
    risk: "chat.approval.google.riskUpdate",
  },
  calendar_delete_event: {
    icon: "clock",
    eyebrow: "chat.approval.google.calendar",
    title: "chat.approval.google.deleteTitle",
    approve: "chat.approval.google.approveDelete",
    risk: "chat.approval.google.riskDelete",
  },
  contacts_create: {
    icon: "user",
    eyebrow: "chat.approval.google.contacts",
    title: "chat.approval.google.contactCreateTitle",
    approve: "chat.approval.google.approveContactCreate",
    risk: "chat.approval.google.riskContactCreate",
  },
  contacts_update: {
    icon: "user",
    eyebrow: "chat.approval.google.contacts",
    title: "chat.approval.google.contactUpdateTitle",
    approve: "chat.approval.google.approveContactUpdate",
    risk: "chat.approval.google.riskContactUpdate",
  },
  contacts_delete: {
    icon: "user",
    eyebrow: "chat.approval.google.contacts",
    title: "chat.approval.google.contactDeleteTitle",
    approve: "chat.approval.google.approveContactDelete",
    risk: "chat.approval.google.riskContactDelete",
  },
};

const FALLBACK_COPY: ActionCopy = {
  icon: "info",
  eyebrow: "chat.approval.google.eyebrow",
  title: "chat.approval.google.genericTitle",
  approve: "chat.approval.google.approveGeneric",
  risk: "chat.approval.google.riskGeneric",
};

const FIELD_KEYS: Readonly<Record<EventField, TranslationKey>> = {
  summary: "chat.approval.google.fieldTitle",
  time: "chat.approval.google.fieldTime",
  location: "chat.approval.google.fieldLocation",
  attendees: "chat.approval.google.fieldGuests",
  description: "chat.approval.google.fieldNotes",
};

const CONTACT_FIELD_KEYS: Readonly<Record<ContactField, TranslationKey>> = {
  name: "chat.approval.google.fieldName",
  emails: "chat.approval.google.fieldEmails",
  phones: "chat.approval.google.fieldPhones",
  organization: "chat.approval.google.fieldOrganization",
  notes: "chat.approval.google.fieldNotes",
};

/**
 * A Gmail, Google Calendar, or Google Contacts action waiting for the person:
 * who the mail goes to and what it says, which message goes to Trash, or the
 * event or contact as it is now beside the proposed change. All mail, event,
 * and contact text is shown verbatim.
 */
export function GoogleApprovalCard({
  approval,
  disabled,
  archived,
  onResolve,
}: GoogleApprovalCardProps) {
  const { t } = useI18n();
  const preview = readGooglePreview(approval);
  const copy = ACTION_COPY[preview.action] ?? FALLBACK_COPY;
  const expired = isApprovalExpired(approval);
  const blocked = disabled || archived || expired;
  const detail = preview.detail;
  return (
    <article
      className={`chat-result chat-tool-step chat-approval chat-approval--google${expired ? " chat-approval--expired" : ""}`}
      role="group"
      aria-label={t(copy.title)}
    >
      <header className="chat-result__head chat-tool-step__head">
        <span className="chat-result__mark" aria-hidden="true">
          <Icon name={copy.icon} size={15} />
        </span>
        <div className="chat-result__heading">
          <p className="eyebrow">{t(copy.eyebrow)}</p>
          <h3>{t(copy.title)}</h3>
        </div>
        <span className="chat-tool-step__badges">
          <ApprovalBadge approval={approval} />
        </span>
      </header>

      {detail?.kind === "send" ? <SendBody preview={detail} /> : null}
      {detail?.kind === "trash" ? <TrashBody preview={detail} /> : null}
      {detail?.kind === "event" ? <EventBody preview={detail} /> : null}
      {detail?.kind === "contact" ? <ContactBody preview={detail} /> : null}

      {preview.incomplete ? (
        <p className="chat-approval__count">{t("chat.approval.google.incomplete")}</p>
      ) : null}
      <p className="chat-approval__risk">
        <Icon name="info" size={14} />
        {ACTION_COPY[preview.action] ? t(copy.risk) : (preview.risk ?? t(copy.risk))}
      </p>
      <ApprovalNotice approval={approval} archived={archived} />
      <footer className="chat-approval__actions">
        <Button
          variant="secondary"
          size="sm"
          onClick={() => onResolve("reject")}
          disabled={blocked}
          {...blockedButtonProps(approval, blocked)}
          aria-label={t("chat.approval.google.rejectAria", { id: approval.id })}
        >
          <Icon name="close" size={14} />
          {t("chat.approval.reject")}
        </Button>
        <Button
          variant="primary"
          size="sm"
          onClick={() => onResolve("approve")}
          disabled={blocked}
          {...blockedButtonProps(approval, blocked)}
          aria-label={`${t(copy.approve)} · #${approval.id}`}
        >
          <Icon name="check" size={14} />
          {t(copy.approve)}
        </Button>
      </footer>
    </article>
  );
}

function Field({ label, children }: { readonly label: string; readonly children: ReactNode }) {
  return (
    <div>
      <dt>{label}</dt>
      <dd>{children}</dd>
    </div>
  );
}

/** The message a reply, forward, or trash is about. */
function MessageSummary({ message }: { readonly message: MailSummary }) {
  const { t } = useI18n();
  return (
    <div className="chat-google__mail">
      <dl className="chat-google__fields">
        {message.from ? <Field label={t("chat.approval.google.from")}>{message.from}</Field> : null}
        {message.subject ? (
          <Field label={t("chat.approval.google.subject")}>{message.subject}</Field>
        ) : null}
        {message.date ? <Field label={t("chat.approval.google.date")}>{message.date}</Field> : null}
      </dl>
      {message.snippet ? <p className="chat-google__snippet">{message.snippet}</p> : null}
    </div>
  );
}

const MODE_KEYS: Readonly<Record<SendPreview["mode"], TranslationKey | null>> = {
  new: null,
  reply: "chat.approval.google.modeReply",
  forward: "chat.approval.google.modeForward",
  draft: "chat.approval.google.modeDraft",
};

function SendBody({ preview }: { readonly preview: SendPreview }) {
  const { t, tp } = useI18n();
  const draft = preview.mode === "draft" ? preview.draft : null;
  const to = draft?.to ?? (preview.to.length > 0 ? preview.to.join(", ") : null);
  const cc = draft?.cc ?? (preview.cc.length > 0 ? preview.cc.join(", ") : null);
  const subject = draft?.subject ?? preview.subject;
  const body = draft?.body ?? preview.body;
  const mode = MODE_KEYS[preview.mode];
  let bodyView: ReactNode;
  if (!body) {
    bodyView = <p className="chat-approval__count">{t("chat.approval.google.emptyBody")}</p>;
  } else if (preview.html && draft === null) {
    bodyView = (
      <HtmlBody
        html={body}
        images={preview.inlineImages}
        name={subject ?? t("chat.approval.google.body")}
      />
    );
  } else {
    bodyView = (
      <pre className="chat-approval__arguments chat-google__body" tabIndex={0}>
        {body}
      </pre>
    );
  }
  return (
    <div className="chat-google">
      {mode ? <p className="chat-approval__label">{t(mode)}</p> : null}
      {preview.original ? <MessageSummary message={preview.original} /> : null}
      <dl className="chat-google__fields">
        <Field label={t("chat.approval.google.to")}>
          {to ?? <span className="chat-google__empty">{t("chat.approval.google.none")}</span>}
        </Field>
        {cc ? <Field label={t("chat.approval.google.cc")}>{cc}</Field> : null}
        <Field label={t("chat.approval.google.subject")}>
          {subject ?? (
            <span className="chat-google__empty">
              {preview.mode === "reply" || preview.mode === "forward"
                ? t("chat.approval.google.subjectFromOriginal")
                : t("chat.approval.google.noSubject")}
            </span>
          )}
        </Field>
      </dl>
      {preview.mode === "draft" && draft === null ? (
        <p className="chat-approval__count">{t("chat.approval.google.draftUnknown")}</p>
      ) : (
        <>
          <p className="chat-approval__label">{t("chat.approval.google.body")}</p>
          {bodyView}
          {preview.bodyTruncated && draft === null ? (
            <p className="chat-approval__count">
              {tp("chat.approval.google.bodyTruncated", preview.bodyChars)}
            </p>
          ) : null}
          {draft === null && preview.inlineImages.length > 0 ? (
            <InlineImages images={preview.inlineImages} totalBytes={preview.inlineBytes} />
          ) : null}
        </>
      )}
    </div>
  );
}

/**
 * The pictures the HTML embeds, exactly the ones that will be sent: each
 * library image through its owner thumbnail, the avatar as its portrait,
 * with the size each has after compression.
 */
function InlineImages({
  images,
  totalBytes,
}: {
  readonly images: readonly InlineImage[];
  readonly totalBytes: number;
}) {
  const { t, tp, formatBytes } = useI18n();
  const attached = images.filter((image) => !image.nameFallback).length;
  return (
    <div className="chat-google__images">
      {attached > 0 ? (
        <p className="chat-approval__label">
          {tp("chat.approval.google.inlineImages", attached, { size: formatBytes(totalBytes) })}
        </p>
      ) : null}
      <ul className="chat-google__image-list">
        {images.map((image, index) => {
          let name = image.name;
          if (image.kind === "avatar") {
            name = image.name
              ? t("chat.approval.google.inlineAvatarOf", { name: image.name })
              : t("chat.approval.google.inlineAvatarDefault");
          } else if (image.kind === "user_avatar") {
            name = t("chat.approval.google.inlineUserAvatar");
          }
          if (image.nameFallback) {
            return (
              <li key={`${image.kind}-${index}`} className="chat-google__image">
                <span className="chat-google__image-blank" aria-hidden="true">
                  <Icon name="info" size={14} />
                </span>
                <span className="chat-google__image-text">
                  <span className="chat-google__image-name">{name}</span>
                  <span className="chat-google__image-size">
                    {t("chat.approval.google.inlineUserAvatarFallback", { name: image.name })}
                  </span>
                </span>
              </li>
            );
          }
          return (
            <li key={`${image.kind}-${index}`} className="chat-google__image">
              {image.previewUrl ? (
                <img
                  src={image.previewUrl}
                  alt={t("chat.approval.google.inlineImageAlt", { name })}
                  width={56}
                  height={56}
                  loading="lazy"
                  decoding="async"
                />
              ) : (
                <span className="chat-google__image-blank" aria-hidden="true">
                  <Icon name="info" size={14} />
                </span>
              )}
              <span className="chat-google__image-text">
                <span className="chat-google__image-name">{name}</span>
                <span className="chat-google__image-size">
                  {image.width !== null && image.height !== null
                    ? t("chat.approval.google.inlineImageSize", {
                        width: image.width,
                        height: image.height,
                        size: formatBytes(image.sizeBytes),
                      })
                    : formatBytes(image.sizeBytes)}
                </span>
              </span>
            </li>
          );
        })}
      </ul>
    </div>
  );
}

/**
 * An HTML mail body rendered as it will look, in the viewer's sandboxed frame
 * (no scripts reach the app, nothing is fetched, so remote images stay blank;
 * the embedded archive pictures are shown from the card's own previews),
 * with the exact source one click away: hidden markup still shows there.
 */
function HtmlBody({
  html,
  images,
  name,
}: {
  readonly html: string;
  readonly images: readonly InlineImage[];
  readonly name: string;
}) {
  const { t } = useI18n();
  const sources = useInlineImageSources(images);
  const named = withFallbackNames(html, fallbackNames(images));
  return (
    <>
      <div className="chat-google__html">
        <SandboxedFrame
          content={withInlineSources(named, previewSources(images, sources))}
          kind="html"
          fileName={name}
          className="chat-google__frame"
          initialHeight={240}
        />
      </div>
      <p className="chat-approval__count">{t("chat.approval.google.htmlNote")}</p>
      <details className="chat-google__source">
        <summary>{t("chat.approval.google.htmlSource")}</summary>
        <pre className="chat-approval__arguments chat-google__body" tabIndex={0}>
          {html}
        </pre>
      </details>
    </>
  );
}

function TrashBody({ preview }: { readonly preview: TrashPreview }) {
  const { t } = useI18n();
  return (
    <div className="chat-google">
      {preview.message ? (
        <MessageSummary message={preview.message} />
      ) : (
        <dl className="chat-google__fields">
          <Field label={t("chat.approval.google.messageId")}>
            <code>{preview.messageId ?? "?"}</code>
          </Field>
        </dl>
      )}
    </div>
  );
}

function EventBody({ preview }: { readonly preview: EventPreview }) {
  const { t } = useI18n();
  const rows = eventRows(preview);
  if (rows.length === 0) {
    return (
      <div className="chat-google">
        <dl className="chat-google__fields">
          <Field label={t("chat.approval.google.eventId")}>
            <code>{preview.eventId ?? "?"}</code>
          </Field>
        </dl>
      </div>
    );
  }
  if (preview.action === "update") {
    return (
      <div className="chat-google">
        <dl className="chat-google__fields chat-google__diff">
          {rows.map((row) => (
            <Field key={row.field} label={t(FIELD_KEYS[row.field])}>
              {row.changed ? (
                <>
                  <span className="chat-google__change">
                    <span className="chat-google__tag">{t("chat.approval.google.current")}</span>
                    <del>{row.current ?? <span className="chat-google__empty">—</span>}</del>
                  </span>
                  <span className="chat-google__change is-new">
                    <span className="chat-google__tag">{t("chat.approval.google.new")}</span>
                    <ins>{row.next ?? <span className="chat-google__empty">—</span>}</ins>
                    <span className="visually-hidden">{t("chat.approval.google.changed")}</span>
                  </span>
                </>
              ) : (
                (row.next ?? row.current ?? <span className="chat-google__empty">—</span>)
              )}
            </Field>
          ))}
        </dl>
        {preview.current === null ? (
          <p className="chat-approval__count">{t("chat.approval.google.currentUnknown")}</p>
        ) : null}
      </div>
    );
  }
  const values = rows.map((row) => ({
    field: row.field,
    value: preview.action === "delete" ? row.current : row.next,
  }));
  return (
    <div className="chat-google">
      <dl className="chat-google__fields">
        {values.map((row) =>
          row.value ? (
            <Field key={row.field} label={t(FIELD_KEYS[row.field])}>
              {row.value}
            </Field>
          ) : null,
        )}
      </dl>
    </div>
  );
}

/** "Now" struck through beside "After", the way an update card shows a change. */
function Change({ current, next }: { readonly current: string | null; readonly next: string | null }) {
  const { t } = useI18n();
  return (
    <>
      <span className="chat-google__change">
        <span className="chat-google__tag">{t("chat.approval.google.current")}</span>
        <del>{current ?? <span className="chat-google__empty">—</span>}</del>
      </span>
      <span className="chat-google__change is-new">
        <span className="chat-google__tag">{t("chat.approval.google.new")}</span>
        <ins>{next ?? <span className="chat-google__empty">—</span>}</ins>
        <span className="visually-hidden">{t("chat.approval.google.changed")}</span>
      </span>
    </>
  );
}

function ContactBody({ preview }: { readonly preview: ContactPreview }) {
  const { t } = useI18n();
  const rows = contactRows(preview);
  const unknown =
    preview.action !== "create" && preview.current === null ? (
      <p className="chat-approval__count">{t("chat.approval.google.contactUnknown")}</p>
    ) : null;
  if (rows.length === 0) {
    return (
      <div className="chat-google">
        <dl className="chat-google__fields">
          <Field label={t("chat.approval.google.contactId")}>
            <code>{preview.resourceName ?? "?"}</code>
          </Field>
        </dl>
        {unknown}
      </div>
    );
  }
  return (
    <div className="chat-google">
      <dl className={`chat-google__fields${preview.action === "update" ? " chat-google__diff" : ""}`}>
        {rows.map((row) => {
          const value = preview.action === "delete" ? row.current : row.next;
          if (preview.action !== "update" && !value) {
            return null;
          }
          return (
            <Field key={row.field} label={t(CONTACT_FIELD_KEYS[row.field])}>
              {row.changed ? (
                <Change current={row.current} next={row.next} />
              ) : (
                (value ?? row.current ?? <span className="chat-google__empty">—</span>)
              )}
            </Field>
          );
        })}
      </dl>
      {unknown}
    </div>
  );
}
