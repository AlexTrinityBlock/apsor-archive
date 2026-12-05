import {
  useCallback,
  useEffect,
  useId,
  useRef,
  useState,
  useSyncExternalStore,
  type ReactNode,
  type RefObject,
} from "react";
import { useQuery } from "@tanstack/react-query";

import { Icon } from "../../component/Icon";
import { Loader } from "../../component/Loader";
import { useI18n } from "../../i18n";
import { isCleanedUpVersion } from "../cleaned-up";
import { useMediaQuery } from "../../agent/hook/useMediaQuery";
import { SandboxedFrame } from "../../viewer/component/SandboxedFrame";
import type { FramedKind } from "../../viewer/component/sandboxed-frame";
import { fetchViewerText, fileContentUrl } from "../../viewer/component/viewer-utils";
import {
  cappedFrameHeight,
  fitsInline,
  INLINE_FRAME_CAP,
  INLINE_FRAME_CAP_NARROW,
  INLINE_FRAME_NARROW_QUERY,
  inlineFrameSlots,
} from "../inline-frame";

/** Box reserved before the framed document reports its height. */
const PLACEHOLDER_HEIGHT = 240;
/** Mount a frame this far before it scrolls into view; drop it past this. */
const NEAR_MARGIN = "800px 0px";

/** The transcript's scroll owner (`ChatPage`); other hosts use the window. */
const TRANSCRIPT_SCROLLER = ".chat-stream__scroll";

/**
 * The observer root. It must be the transcript scroller: a root margin only
 * extends the root, so with the window as root a card below the transcript's
 * fold would be clipped by the scroller and never count as near.
 */
function observerRoot(element: HTMLElement): HTMLElement | null {
  return element.closest<HTMLElement>(TRANSCRIPT_SCROLLER);
}

/**
 * Whether the element is within `NEAR_MARGIN` of the transcript viewport.
 * Without IntersectionObserver (tests, very old browsers) it counts as near.
 */
function useNearViewport(ref: RefObject<HTMLElement | null>): boolean {
  const [near, setNear] = useState(
    () => typeof window !== "undefined" && typeof IntersectionObserver === "undefined",
  );
  useEffect(() => {
    const element = ref.current;
    if (element === null || typeof IntersectionObserver === "undefined") {
      return;
    }
    const observer = new IntersectionObserver(
      (entries) => {
        const entry = entries[entries.length - 1];
        if (entry) {
          setNear(entry.isIntersecting);
        }
      },
      { root: observerRoot(element), rootMargin: NEAR_MARGIN },
    );
    observer.observe(element);
    return () => observer.disconnect();
  }, [ref]);
  return near;
}

const subscribeSlots = (listener: () => void) => inlineFrameSlots.subscribe(listener);

/**
 * Holds one of the transcript's live-frame slots while the card wants to
 * frame its document (near the viewport and loaded).
 */
function useFrameSlot(wanted: boolean): { live: boolean; claim: () => void } {
  const id = useId();
  const live = useSyncExternalStore(
    subscribeSlots,
    () => inlineFrameSlots.has(id),
    () => false,
  );
  const full = useSyncExternalStore(
    subscribeSlots,
    () => inlineFrameSlots.isFull(),
    () => true,
  );
  useEffect(() => {
    if (!wanted) {
      return;
    }
    inlineFrameSlots.acquire(id);
    return () => inlineFrameSlots.release(id);
  }, [wanted, id]);
  // An evicted card takes a slot back as soon as one frees up.
  useEffect(() => {
    if (wanted && !live && !full) {
      inlineFrameSlots.acquire(id);
    }
  }, [wanted, live, full, id]);
  const claim = useCallback(() => {
    inlineFrameSlots.acquire(id);
  }, [id]);
  return { live: wanted && live, claim };
}

/** Why the frame is not shown: a cleaned-up version, or a load error with a retry. */
function FrameErrorNote({
  cleanedUp,
  onRetry,
}: {
  readonly cleanedUp: boolean;
  readonly onRetry: () => void;
}) {
  const { t } = useI18n();
  if (cleanedUp) {
    return (
      <span className="chat-frame__note" role="note">
        <span>{t("chat.resource.cleanedUp")}</span>
      </span>
    );
  }
  return (
    <span className="chat-frame__note" role="note">
      <span>{t("chat.resource.frame.error")}</span>
      <button type="button" className="chat-frame__retry" onClick={onRetry}>
        {t("chat.resource.frame.retry")}
      </button>
    </span>
  );
}

interface InlineFramePreviewProps {
  readonly fileId: number;
  readonly kind: FramedKind;
  readonly fileName: string;
  /** The ordinary card preview, shown when the file cannot render inline. */
  readonly fallback: ReactNode;
  /** Opens the full viewer (the chat preview dialog); absent on a static card. */
  readonly onOpen?: () => void;
}

/**
 * A shown HTML or SVG file rendered inside its chat card.
 *
 * The render is the viewer's `SandboxedFrame` (sandbox `allow-scripts` only,
 * the fetch-blocking `srcdoc`, the height message as the only channel), so
 * the chat adds no second path. The card fetches the stored original like the
 * viewer does (same query key, so the dialog reuses it), mounts the frame
 * only near the viewport and within the transcript's live-frame limit, caps
 * its height with a fade and an "Open" action, and keeps the framed page
 * inert until the reader clicks it, so it never takes scroll or focus.
 */
export function InlineFramePreview({
  fileId,
  kind,
  fileName,
  fallback,
  onOpen,
}: InlineFramePreviewProps) {
  const { t } = useI18n();
  const hostRef = useRef<HTMLDivElement>(null);
  const near = useNearViewport(hostRef);
  const narrow = useMediaQuery(INLINE_FRAME_NARROW_QUERY);
  const cap = narrow ? INLINE_FRAME_CAP_NARROW : INLINE_FRAME_CAP;
  const [height, setHeight] = useState<number | null>(null);
  const [interactive, setInteractive] = useState(false);

  const query = useQuery({
    queryKey: ["viewer", "file-text", fileId],
    queryFn: ({ signal }) => fetchViewerText(fileContentUrl(fileId), signal),
    enabled: near,
    retry: false,
    staleTime: 5 * 60_000,
  });
  const content = query.data;
  const failed = query.isError || (content !== undefined && !fitsInline(content));
  // Only a document that will really be framed takes one of the live slots.
  const { live, claim } = useFrameSlot(near && content !== undefined && !failed);

  // A page that leaves the live set starts inert again when it comes back.
  const [wasLive, setWasLive] = useState(live);
  if (wasLive !== live) {
    setWasLive(live);
    if (!live) {
      setInteractive(false);
    }
  }

  const reported = height ?? PLACEHOLDER_HEIGHT;
  const { visible, clipped } = cappedFrameHeight(reported, cap);

  let body: ReactNode;
  if (failed) {
    body = (
      <>
        {fallback}
        {query.isError ? (
          <FrameErrorNote
            cleanedUp={isCleanedUpVersion(query.error)}
            onRetry={() => void query.refetch()}
          />
        ) : null}
      </>
    );
  } else if (content === undefined || !live) {
    const paused = content !== undefined && near && !live;
    body = (
      <div className="chat-frame__placeholder" style={{ height: visible }}>
        {paused ? (
          <button type="button" className="chat-frame__resume" onClick={claim}>
            <Icon name="maximize" size={13} />
            <span>{t("chat.resource.frame.resume")}</span>
          </button>
        ) : (
          <span className="chat-frame__loading" role="status">
            <Loader size={16} />
            <span>{t("chat.resource.frame.loading")}</span>
          </span>
        )}
      </div>
    );
  } else {
    body = (
      <div className="chat-frame__viewport" style={{ height: visible }}>
        <div className="chat-frame__stage" inert={!interactive}>
          <SandboxedFrame
            content={content}
            kind={kind}
            fileName={fileName}
            className="chat-frame__frame"
            initialHeight={reported}
            onHeightChange={setHeight}
          />
        </div>
        {interactive ? null : (
          <button
            type="button"
            className="chat-frame__activate"
            onClick={() => setInteractive(true)}
            aria-label={t("chat.resource.frame.interactAria", { name: fileName })}
          >
            <span className="chat-frame__activate-hint" aria-hidden="true">
              {t("chat.resource.frame.interact")}
            </span>
          </button>
        )}
        {clipped ? (
          <div className="chat-frame__fade">
            {onOpen ? (
              <button type="button" className="chat-frame__more" onClick={onOpen}>
                <span>{t("chat.resource.frame.openFull")}</span>
                <Icon name="maximize" size={12} />
              </button>
            ) : null}
          </div>
        ) : null}
      </div>
    );
  }

  // One stable host element, so the viewport observer never loses its target.
  const state = failed ? " chat-frame--fallback" : "";
  return (
    <div
      className={`chat-frame${state}${interactive ? " is-interactive" : ""}`}
      ref={hostRef}
    >
      {body}
    </div>
  );
}
