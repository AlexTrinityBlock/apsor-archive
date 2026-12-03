import { useEffect, useMemo, useRef, useState } from "react";

import { useI18n } from "../../i18n";
import {
  buildSandboxedSrcdoc,
  readFrameHeight,
  type FramedKind,
} from "./sandboxed-frame";

interface SandboxedFrameProps {
  readonly content: string;
  readonly kind: FramedKind;
  readonly fileName: string;
}

/** Height used until (or unless) the framed document reports its own. */
const DEFAULT_FRAME_HEIGHT = 480;

/**
 * Render an HTML or SVG file in a sandboxed, network-less `srcdoc` frame.
 *
 * `sandbox="allow-scripts"` and nothing else: the document runs in an opaque
 * origin, so it cannot reach this app, submit forms, open pop-ups, or navigate
 * the top window. The only channel back is the height message, filtered by
 * `readFrameHeight` (source and shape); every other message is ignored.
 */
export function SandboxedFrame(props: SandboxedFrameProps) {
  // A new document starts over at the default height.
  return <FramedDocument key={`${props.kind}:${props.content}`} {...props} />;
}

function FramedDocument({ content, kind, fileName }: SandboxedFrameProps) {
  const { t } = useI18n();
  const frameRef = useRef<HTMLIFrameElement>(null);
  const [height, setHeight] = useState(DEFAULT_FRAME_HEIGHT);
  const srcDoc = useMemo(() => buildSandboxedSrcdoc(content, kind), [content, kind]);

  useEffect(() => {
    function onMessage(event: MessageEvent) {
      const reported = readFrameHeight(event, frameRef.current?.contentWindow);
      if (reported !== null) {
        setHeight(reported);
      }
    }
    window.addEventListener("message", onMessage);
    return () => window.removeEventListener("message", onMessage);
  }, [srcDoc]);

  return (
    <iframe
      ref={frameRef}
      className="viewer-frame"
      title={t("library.viewer.frame.title", { name: fileName })}
      sandbox="allow-scripts"
      referrerPolicy="no-referrer"
      srcDoc={srcDoc}
      style={{ height }}
    />
  );
}
