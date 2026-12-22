// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";

import type { AgentApprovalSchema } from "../generated-apis-types/schemas";
import {
  contactRows,
  eventRows,
  isGoogleApproval,
  readGooglePreview,
  type ContactPreview,
  type InlineImage,
  fallbackNames,
  withFallbackNames,
  withInlineSources,
  BLANK_IMAGE,
  previewSources,
} from "./google-approval";

function approval(toolName: string, preview: Record<string, unknown>): AgentApprovalSchema {
  return {
    id: 7,
    tool_name: toolName,
    tool_call_id: "call-7",
    preview,
    requested_at: "2026-12-19T10:00:00Z",
  } as unknown as AgentApprovalSchema;
}

describe("isGoogleApproval", () => {
  test("matches the google_action mode only", () => {
    expect(isGoogleApproval(approval("gmail_send", { mode: "google_action" }))).toBe(true);
    expect(isGoogleApproval(approval("save_memory", { mode: "save" }))).toBe(false);
  });
});

describe("readGooglePreview", () => {
  test("lists the embedded images with where their previews load from", () => {
    const preview = readGooglePreview(
      approval("gmail_send", {
        mode: "google_action",
        action: "gmail_send",
        send_mode: "new",
        to: ["a@example.com"],
        subject: "Photos",
        body: '<img src="archive:file/12">',
        html: true,
        inline_bytes: 1500,
        inline_images: [
          { kind: "file", file_id: 12, placeholder: "archive:file/12", file_name: "harbour.png", mime_type: "image/jpeg", width: 1600, height: 1067, size_bytes: 1000 },
          { kind: "avatar", source: "preset", preset_id: "quill", name: "Quill", mime_type: "image/png", width: 192, height: 192, size_bytes: 400 },
          { kind: "avatar", source: "custom", companion_id: 3, frame_id: 9, version: "abc", name: "Mo", mime_type: "image/png", width: 96, height: 144, size_bytes: 80 },
          { kind: "avatar", source: "default", name: "", mime_type: "image/png", width: 512, height: 512, size_bytes: 20 },
          { kind: "unknown" },
        ],
      }),
    );
    expect(preview.detail?.kind).toBe("send");
    if (preview.detail?.kind !== "send") return;
    expect(preview.detail.inlineBytes).toBe(1500);
    expect(preview.detail.inlineImages.map((image) => image.previewUrl)).toEqual([
      "/api/v1/files/12/thumbnail",
      "/companions/quill/portrait.avif",
      "/api/v1/companions/3/frames/9/image?v=abc",
      "/icon-512.png",
    ]);
    expect(preview.detail.inlineImages[0]).toMatchObject({
      name: "harbour.png",
      placeholder: "archive:file/12",
      sizeBytes: 1000,
    });
    expect(preview.detail.inlineImages[1]?.placeholder).toBeNull();
    expect(preview.detail.inlineImages[1]).toMatchObject({ kind: "avatar", name: "Quill" });
  });

  test("reads the person's own avatar, and the name that stands in when there is none", () => {
    const preview = readGooglePreview(
      approval("gmail_send", {
        mode: "google_action",
        action: "gmail_send",
        send_mode: "new",
        to: ["a@example.com"],
        subject: "Hi",
        body: '<img src="archive:user-avatar">',
        html: true,
        inline_images: [
          { kind: "user_avatar", user_id: 4, version: "0123abcd", placeholder: "archive:user-avatar", mime_type: "image/jpeg", width: 192, height: 192, size_bytes: 300 },
          { kind: "user_avatar", user_id: 4, placeholder: "archive:user-avatar", fallback: "name", name: "Ann Lee" },
        ],
      }),
    );
    if (preview.detail?.kind !== "send") throw new Error("not a send");
    const [withAvatar, withName] = preview.detail.inlineImages;
    expect(withAvatar).toMatchObject({
      kind: "user_avatar",
      nameFallback: false,
      previewUrl: "/api/v1/users/4/avatar?v=0123abcd",
      sizeBytes: 300,
    });
    expect(withName).toMatchObject({ kind: "user_avatar", nameFallback: true, name: "Ann Lee", previewUrl: null });
    expect(fallbackNames(preview.detail.inlineImages)).toEqual(new Map([["archive:user-avatar", "Ann Lee"]]));
  });

  test("reads a reply with its original message", () => {
    const preview = readGooglePreview(
      approval("gmail_send", {
        mode: "google_action",
        action: "gmail_send",
        send_mode: "reply",
        to: ["a@example.com"],
        cc: [],
        subject: null,
        body: "Thanks!",
        body_chars: 7,
        body_truncated: false,
        original: { id: "m1", from: "a@example.com", to: "me", subject: "Hi", date: "d", snippet: "s" },
      }),
    );
    expect(preview.detail).toMatchObject({
      kind: "send",
      mode: "reply",
      to: ["a@example.com"],
      subject: null,
      body: "Thanks!",
      original: { from: "a@example.com", subject: "Hi" },
    });
  });

  test("marks an HTML body so the card renders it", () => {
    const send = (extra: Record<string, unknown>) =>
      readGooglePreview(
        approval("gmail_send", {
          mode: "google_action",
          action: "gmail_send",
          send_mode: "new",
          to: ["a@example.com"],
          subject: "News",
          body: "<h1>Daily</h1>",
          ...extra,
        }),
      ).detail;
    expect(send({ html: true })).toMatchObject({ kind: "send", html: true, body: "<h1>Daily</h1>" });
    expect(send({})).toMatchObject({ kind: "send", html: false });
  });

  test("reads a trash with only the id when Google was not asked", () => {
    const preview = readGooglePreview(
      approval("gmail_trash", {
        mode: "google_action",
        action: "gmail_trash",
        message_id: "m9",
        preview_incomplete: true,
      }),
    );
    expect(preview.incomplete).toBe(true);
    expect(preview.detail).toEqual({ kind: "trash", messageId: "m9", message: null });
  });
});

describe("eventRows", () => {
  const update = readGooglePreview(
    approval("calendar_update_event", {
      mode: "google_action",
      action: "calendar_update_event",
      calendar_id: "primary",
      event_id: "e1",
      changes: { start: "2026-12-20T10:00", end: "2026-12-20T11:00", location: "Café" },
      current: {
        id: "e1",
        summary: "Lunch",
        start: "2026-12-20T12:00",
        end: "2026-12-20T13:00",
        all_day: false,
        location: "Café",
        attendees: ["b@example.com"],
      },
    }),
  );

  test("an update keeps unnamed fields and marks only real changes", () => {
    if (update.detail?.kind !== "event") throw new Error("expected an event");
    const rows = eventRows(update.detail);
    expect(rows.map((row) => [row.field, row.changed])).toEqual([
      ["summary", false],
      ["time", true],
      ["location", false],
      ["attendees", false],
    ]);
    expect(rows[0]).toMatchObject({ current: "Lunch", next: "Lunch" });
    expect(rows[1].next).toBe("2026-12-20T10:00 – 2026-12-20T11:00");
  });

  test("a delete shows only the event as it is now", () => {
    const remove = readGooglePreview(
      approval("calendar_delete_event", {
        mode: "google_action",
        action: "calendar_delete_event",
        event_id: "e1",
        current: { summary: "Lunch", start: "s", end: "s", all_day: true },
      }),
    );
    if (remove.detail?.kind !== "event") throw new Error("expected an event");
    expect(eventRows(remove.detail)).toEqual([
      { field: "summary", current: "Lunch", next: null, changed: false },
      { field: "time", current: "s", next: null, changed: false },
    ]);
  });
});

describe("contact previews", () => {
  const current = {
    resource_name: "people/c1",
    display_name: "Ann Lee",
    given_name: "Ann",
    family_name: "Lee",
    emails: ["ann@example.com"],
    phones: ["+886 2 1234 5678"],
    organization: "Acme",
    notes: "",
  };

  function contact(action: string, extra: Record<string, unknown>): ContactPreview {
    const detail = readGooglePreview(
      approval(action, { mode: "google_action", action, ...extra }),
    ).detail;
    if (detail?.kind !== "contact") throw new Error("not a contact preview");
    return detail;
  }

  test("an update keeps the name part it does not set and marks only changes", () => {
    const preview = contact("contacts_update", {
      resource_name: "people/c1",
      changes: { family_name: "Wu", phones: ["+1 555 0100"] },
      current,
    });
    expect(preview.action).toBe("update");
    const rows = contactRows(preview);
    expect(rows.find((row) => row.field === "name")).toEqual({
      field: "name",
      current: "Ann Lee",
      next: "Ann Wu",
      changed: true,
    });
    expect(rows.find((row) => row.field === "emails")).toMatchObject({
      next: "ann@example.com",
      changed: false,
    });
    expect(rows.find((row) => row.field === "phones")?.changed).toBe(true);
  });

  test("a delete shows only the contact as it is now", () => {
    const preview = contact("contacts_delete", { resource_name: "people/c1", current });
    const rows = contactRows(preview);
    expect(rows.map((row) => row.field)).toEqual(["name", "emails", "phones", "organization"]);
    expect(rows.every((row) => row.next === null && !row.changed)).toBe(true);
  });

  test("a create shows only the new fields", () => {
    const preview = contact("contacts_create", {
      changes: { given_name: "Bo", emails: ["bo@example.com"] },
    });
    expect(preview.current).toBeNull();
    expect(contactRows(preview)).toEqual([
      { field: "name", current: null, next: "Bo", changed: false },
      { field: "emails", current: null, next: "bo@example.com", changed: false },
    ]);
  });
});

describe("withInlineSources", () => {
  const sources = new Map([
    ["archive:file/12", "data:image/jpeg;base64,AAA"],
    ["archive:avatar", "data:image/png;base64,BBB"],
  ]);

  test("swaps each placeholder src, however it is quoted, for its loaded picture", () => {
    const html =
      '<img src="archive:file/12"><img SRC = \'archive:avatar\' alt="me"><img src=archive:file/12>' +
      '<img src=archive:avatar/>';
    expect(withInlineSources(html, sources)).toBe(
      '<img src="data:image/jpeg;base64,AAA"><img SRC = "data:image/png;base64,BBB" alt="me">' +
        '<img src="data:image/jpeg;base64,AAA"><img src="data:image/png;base64,BBB"/>',
    );
  });

  test("leaves other sources, longer ids, and unknown placeholders alone", () => {
    const html =
      '<img src="archive:file/123"><img src="https://example.com/a.png"><img src="archive:file/7">' +
      "<p>archive:avatar</p>";
    expect(withInlineSources(html, sources)).toBe(html);
  });
});

describe("previewSources", () => {
  const image = (placeholder: string | null) => ({ placeholder }) as unknown as InlineImage;

  test("a picture still loading or that failed is blank, never a broken archive: source", () => {
    const images = [image("archive:avatar"), image("archive:file/3"), image(null)];
    expect([...previewSources(images, null)]).toEqual([
      ["archive:avatar", BLANK_IMAGE],
      ["archive:file/3", BLANK_IMAGE],
    ]);
    const loaded = new Map([["archive:avatar", "data:image/jpeg;base64,AAA"]]);
    expect([...previewSources(images, loaded)]).toEqual([
      ["archive:avatar", "data:image/jpeg;base64,AAA"],
      ["archive:file/3", BLANK_IMAGE],
    ]);
  });
});

describe("withFallbackNames", () => {
  test("replaces each user-avatar img with the escaped name, however it is quoted", () => {
    const names = new Map([["archive:user-avatar", '<script>&"x\'']]);
    const html =
      '<p>Hi</p><img alt="a > b" src="archive:user-avatar"><IMG src=archive:user-avatar/>' +
      '<img src="archive:file/3">';
    const span = '<span style="font-weight:600">&lt;script&gt;&amp;&quot;x&#x27;</span>';
    expect(withFallbackNames(html, names)).toBe(`<p>Hi</p>${span}${span}<img src="archive:file/3">`);
  });

  test("leaves the body alone when no name stands in", () => {
    const html = '<img src="archive:user-avatar">';
    expect(withFallbackNames(html, new Map())).toBe(html);
  });
});
