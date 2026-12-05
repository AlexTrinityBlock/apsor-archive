/**
 * Pure helpers for showing an HTML or SVG file in a sandboxed `srcdoc` frame.
 *
 * Layers (docs/security.md, "HTML and SVG previews"):
 * 1. The iframe gets `sandbox="allow-scripts"` only: an opaque origin, so its
 *    scripts cannot read this app's cookies, storage, DOM, or API, and it may
 *    not submit forms, open pop-ups, or navigate the top window.
 * 2. The document is `srcdoc`, and its very first `<head>` child is a
 *    Content-Security-Policy meta element that blocks every fetch (scripts and
 *    styles may only be inline; images only `data:`/`blob:`). The author's
 *    markup always comes after it. A later CSP meta the author adds can only
 *    add restrictions: every policy must allow a request, so a second policy
 *    never loosens the first.
 * 3. The frame talks to the app only through `postMessage`, and the app
 *    accepts one fixed message (`readFrameHeight`).
 * 4. The app document's own `frame-src 'self'` header stops the frame from
 *    navigating itself (script, link, or meta refresh) to another site.
 */

/** The policy prepended to every framed document. */
export const FRAME_CONTENT_SECURITY_POLICY =
  "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data: blob:; font-src data:; media-src data: blob:";

/**
 * The frame's whole `sandbox` attribute. Never add `allow-same-origin`,
 * `allow-popups`, `allow-forms`, or `allow-top-navigation`: every surface
 * (viewer, chat card) renders through `SandboxedFrame`, which uses this alone.
 */
export const FRAME_SANDBOX = "allow-scripts";

/** The only message type the app accepts from a framed document. */
export const FRAME_HEIGHT_MESSAGE = "apsor-frame-height";

/** Bounds of a reported content height, in CSS pixels. */
export const FRAME_MIN_HEIGHT = 80;
export const FRAME_MAX_HEIGHT = 20_000;

export type FramedKind = "html" | "svg";

/**
 * Reports the content height to the parent whenever it changes. It is fixed
 * text (never built from file content) and only ever sends a number.
 */
const HEIGHT_REPORTER = `(function(){var last=-1;function report(){var d=document.documentElement;var b=document.body;var h=Math.ceil(Math.max(d?d.scrollHeight:0,b?b.scrollHeight:0));if(h!==last){last=h;parent.postMessage({type:"${FRAME_HEIGHT_MESSAGE}",height:h},"*");}}if(typeof ResizeObserver==="function"){new ResizeObserver(report).observe(document.documentElement);}addEventListener("load",report);setTimeout(report,0);})();`;

/** A neutral page for the framed content: no app styles reach it. */
const BASE_STYLE =
  "html{color-scheme:light;}body{margin:0;padding:16px;background:#fff;color:#111;font-family:system-ui,sans-serif;}";
const SVG_STYLE =
  "body{display:flex;justify-content:center;}body>svg{max-width:100%;height:auto;}";

function escapeAttribute(value: string): string {
  return value.replace(/&/g, "&amp;").replace(/"/g, "&quot;").replace(/</g, "&lt;");
}

/** The fixed head every framed document starts with; the CSP comes first. */
export function frameHead(kind: FramedKind): string {
  const style = kind === "svg" ? BASE_STYLE + SVG_STYLE : BASE_STYLE;
  return (
    "<!doctype html><html><head>" +
    `<meta http-equiv="Content-Security-Policy" content="${escapeAttribute(FRAME_CONTENT_SECURITY_POLICY)}">` +
    '<meta charset="utf-8">' +
    '<meta name="referrer" content="no-referrer">' +
    `<style>${style}</style>` +
    `<script>${HEIGHT_REPORTER}</script>`
  );
}

/**
 * Build the `srcdoc` for one HTML or SVG file.
 *
 * The author's document follows the fixed head unchanged: the HTML parser
 * ignores its second doctype and `<html>`/`<head>` tags and keeps its head
 * elements and body, so it renders as written. An SVG is a fragment inside
 * the body. Nothing is stripped from the author's markup; the sandbox and the
 * policy, not sanitizing, are the boundary.
 */
export function buildSandboxedSrcdoc(content: string, kind: FramedKind): string {
  const body = content.replace(/^\uFEFF/, "");
  if (kind === "svg") {
    // An XML prolog or doctype is not HTML; drop them so the SVG parses inline.
    const svg = body.replace(/^\s*<\?xml[^>]*\?>/i, "").replace(/^\s*<!doctype[^>]*>/i, "");
    return `${frameHead(kind)}</head><body>${svg}</body></html>`;
  }
  return frameHead(kind) + body;
}

/**
 * Read a height message from the framed document, or `null` for anything else.
 *
 * Only a message whose `source` is the frame's own window and whose data is
 * exactly `{type: "apsor-frame-height", height: <finite number>}` counts; the
 * height is clamped to the bounds. Every other message is ignored.
 */
export function readFrameHeight(
  event: Pick<MessageEvent, "source" | "data">,
  frameWindow: MessageEventSource | Window | null | undefined,
): number | null {
  if (!frameWindow || event.source !== frameWindow) {
    return null;
  }
  const data: unknown = event.data;
  if (typeof data !== "object" || data === null || Array.isArray(data)) {
    return null;
  }
  const keys = Object.keys(data);
  if (keys.length !== 2 || !keys.includes("type") || !keys.includes("height")) {
    return null;
  }
  const record = data as { readonly type: unknown; readonly height: unknown };
  if (record.type !== FRAME_HEIGHT_MESSAGE) {
    return null;
  }
  if (typeof record.height !== "number" || !Number.isFinite(record.height)) {
    return null;
  }
  return Math.min(FRAME_MAX_HEIGHT, Math.max(FRAME_MIN_HEIGHT, Math.ceil(record.height)));
}
