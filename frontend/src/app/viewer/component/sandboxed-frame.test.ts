// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";

import {
  buildSandboxedSrcdoc,
  FRAME_CONTENT_SECURITY_POLICY,
  FRAME_HEIGHT_MESSAGE,
  FRAME_MAX_HEIGHT,
  FRAME_MIN_HEIGHT,
  readFrameHeight,
} from "./sandboxed-frame";

const CSP_META = `<meta http-equiv="Content-Security-Policy" content="${FRAME_CONTENT_SECURITY_POLICY}">`;

describe("FRAME_CONTENT_SECURITY_POLICY", () => {
  test("blocks every fetch and allows only inline code and data images", () => {
    const directives = FRAME_CONTENT_SECURITY_POLICY.split(";").map((part) => part.trim());
    expect(directives[0]).toBe("default-src 'none'");
    expect(directives).toContain("script-src 'unsafe-inline'");
    expect(directives).toContain("style-src 'unsafe-inline'");
    expect(directives).toContain("img-src data: blob:");
    // No directive names a network scheme, a host, or 'self'.
    expect(FRAME_CONTENT_SECURITY_POLICY).not.toMatch(/https?:|\*|'self'|connect-src/);
  });
});

describe("buildSandboxedSrcdoc", () => {
  test("puts the policy first in head, before any author content", () => {
    const hostile =
      '<meta http-equiv="Content-Security-Policy" content="default-src *"><script>fetch("https://example.com")</script>';
    const doc = buildSandboxedSrcdoc(hostile, "html");
    expect(doc.startsWith(`<!doctype html><html><head>${CSP_META}`)).toBe(true);
    expect(doc.indexOf(CSP_META)).toBeLessThan(doc.indexOf(hostile));
    expect(doc.endsWith(hostile)).toBe(true);
    // Exactly one policy of ours; the author's later one can only add restrictions.
    expect(doc.split(CSP_META)).toHaveLength(2);
  });

  test("keeps a full author document intact after the fixed head", () => {
    const page = "<!doctype html><html><head><title>Plan</title></head><body><h1>Hi</h1></body></html>";
    const doc = buildSandboxedSrcdoc(`\uFEFF${page}`, "html");
    expect(doc.endsWith(page)).toBe(true);
    expect(doc).toContain('<meta name="referrer" content="no-referrer">');
  });

  test("the height reporter is fixed text that posts only the height message", () => {
    const one = buildSandboxedSrcdoc("<p>a</p>", "html");
    const two = buildSandboxedSrcdoc("<p>b</p>", "html");
    const head = (doc: string) => doc.slice(0, doc.lastIndexOf("<p>"));
    expect(head(one)).toBe(head(two));
    expect(one).toContain(`type:"${FRAME_HEIGHT_MESSAGE}",height:h`);
  });

  test("wraps an SVG in a minimal document with the same policy", () => {
    const svg = '<?xml version="1.0"?>\n<!DOCTYPE svg><svg xmlns="http://www.w3.org/2000/svg"><rect/></svg>';
    const doc = buildSandboxedSrcdoc(svg, "svg");
    expect(doc.startsWith(`<!doctype html><html><head>${CSP_META}`)).toBe(true);
    expect(doc).toContain('</head><body><svg xmlns="http://www.w3.org/2000/svg"><rect/></svg></body></html>');
    expect(doc).not.toContain("<?xml");
  });
});

describe("readFrameHeight", () => {
  const frame = { name: "frame-window" } as unknown as Window;
  const other = { name: "other-window" } as unknown as Window;
  const message = (data: unknown, source: unknown = frame) =>
    ({ data, source }) as unknown as MessageEvent;

  test("accepts the exact height message from the frame and clamps it", () => {
    expect(readFrameHeight(message({ type: FRAME_HEIGHT_MESSAGE, height: 640.2 }), frame)).toBe(641);
    expect(readFrameHeight(message({ type: FRAME_HEIGHT_MESSAGE, height: 3 }), frame)).toBe(
      FRAME_MIN_HEIGHT,
    );
    expect(readFrameHeight(message({ type: FRAME_HEIGHT_MESSAGE, height: 1e9 }), frame)).toBe(
      FRAME_MAX_HEIGHT,
    );
  });

  test("ignores another source, a missing frame, and every other shape", () => {
    const valid = { type: FRAME_HEIGHT_MESSAGE, height: 300 };
    expect(readFrameHeight(message(valid, other), frame)).toBeNull();
    expect(readFrameHeight(message(valid, null), frame)).toBeNull();
    expect(readFrameHeight(message(valid), null)).toBeNull();
    for (const data of [
      null,
      "apsor-frame-height",
      300,
      [FRAME_HEIGHT_MESSAGE, 300],
      { type: "something-else", height: 300 },
      { type: FRAME_HEIGHT_MESSAGE },
      { type: FRAME_HEIGHT_MESSAGE, height: "300" },
      { type: FRAME_HEIGHT_MESSAGE, height: Number.NaN },
      { type: FRAME_HEIGHT_MESSAGE, height: Number.POSITIVE_INFINITY },
      { type: FRAME_HEIGHT_MESSAGE, height: 300, url: "/api/v1/files" },
    ]) {
      expect(readFrameHeight(message(data), frame)).toBeNull();
    }
  });
});
