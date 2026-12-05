import { useEffect, useMemo, useRef, useState } from "react";

import { useI18n } from "../../i18n";
import {
  buildSandboxedSrcdoc,
  FRAME_SANDBOX,
  readFrameHeight,
  type FramedKind,
} from "./sandboxed-frame";

interface SandboxedFrameProps {
  readonly content: string;
  readonly kind: FramedKind;
  readonly fileName: string;
  /** Styling hook for the surface (viewer sheet or chat card); defaults to the viewer's. */
  readonly className?: string;
  /** Height used until the framed document reports its own. */
  readonly initialHeight?: number;
  /** Called with each accepted (clamped) height report. */
  readonly onHeightChange?: (height: number) => void;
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
 *
 * This is the one renderer for HTML and SVG files: the File Library viewer,
 * the chat preview dialog, and the inline chat card all use it, so the props
 * only style and size the frame; none of them can change the sandbox, the
 * `srcdoc`, or the message filter.
 */
export function SandboxedFrame(props: SandboxedFrameProps) {
  // A new document starts over at the default height.
  return <FramedDocument key={`${props.kind}:${props.content}`} {...props} />;
}

function FramedDocument({
  content,
  kind,
  fileName,
  className = "viewer-frame",
  initialHeight = DEFAULT_FRAME_HEIGHT,
  onHeightChange,
}: SandboxedFrameProps) {
  const { t } = useI18n();
  const frameRef = useRef<HTMLIFrameElement>(null);
  const [height, setHeight] = useState(initialHeight);
  const srcDoc = useMemo(() => buildSandboxedSrcdoc(content, kind), [content, kind]);
  const onHeightRef = useRef(onHeightChange);

  useEffect(() => {
    onHeightRef.current = onHeightChange;
  }, [onHeightChange]);

  useEffect(() => {
    function onMessage(event: MessageEvent) {
      const reported = readFrameHeight(event, frameRef.current?.contentWindow);
      if (reported !== null) {
        setHeight(reported);
        onHeightRef.current?.(reported);
      }
    }
    window.addEventListener("message", onMessage);
    return () => window.removeEventListener("message", onMessage);
  }, [srcDoc]);

  return (
    <iframe
      ref={frameRef}
      className={className}
      title={t("library.viewer.frame.title", { name: fileName })}
      sandbox={FRAME_SANDBOX}
      referrerPolicy="no-referrer"
      srcDoc={srcDoc}
      style={{ height }}
    />
  );
}
