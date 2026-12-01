import {
  useEffect,
  useId,
  useLayoutEffect,
  useReducer,
  useRef,
  useState,
} from "react";

import { Icon } from "../../component/Icon";
import { useI18n, type Translate } from "../../i18n";
import { reasoningElapsedMs } from "../hook/reasoning-stream";
import { isNearBottom } from "../scroll-follow";
import { reasoningOmittedChars } from "../tool-raw";
import {
  initialThinkingPanel,
  recallThinkingPin,
  rememberThinkingPin,
  splitThinkingDuration,
  thinkingBodyMode,
  thinkingPanelReducer,
} from "../thinking-panel";

interface ThinkingBlockProps {
  /** Provider reasoning/thinking text. It is plain text, never Markdown. */
  readonly text: string;
  /** Provider-reported reasoning tokens for this step, when available. */
  readonly tokens?: number | null;
  /** The step is thinking right now: reasoning streams and no answer yet. */
  readonly thinking?: boolean;
  /** Closed thinking time in ms (persisted, or the live step's closed spans). */
  readonly durationMs?: number | null;
  /** Epoch ms when the live step's open thinking span started. */
  readonly thinkingSince?: number | null;
  /** Remembers the reader's manual choice across the live-to-saved swap. */
  readonly pinKey?: string | null;
  /** The saved text was cut to the storage limit before it was persisted. */
  readonly truncated?: boolean;
  /** The reasoning length before that cut, when the server recorded it. */
  readonly originalChars?: number | null;
}

/** Pixels from the bottom that still count as following the live reasoning. */
const FOLLOW_THRESHOLD_PX = 12;

function formatDuration(ms: number, t: Translate): string {
  const { minutes, seconds } = splitThinkingDuration(ms);
  return minutes > 0
    ? t("chat.assistant.durationMinutes", { minutes, seconds })
    : t("chat.assistant.durationSeconds", { seconds });
}

/** An honest line for reasoning that was cut before it was saved. */
function truncationNote(
  text: string,
  originalChars: number | null,
  t: Translate,
  formatNumber: (value: number) => string,
): string {
  const omitted = reasoningOmittedChars(text, originalChars);
  return omitted !== null && originalChars !== null
    ? t("chat.assistant.thinkingTruncated", {
        omitted: formatNumber(omitted),
        original: formatNumber(originalChars),
      })
    : t("chat.assistant.thinkingTruncatedUnknown");
}

/** Re-render once a second while `active`, returning the current epoch ms. */
function useSecondTicker(active: boolean): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!active) {
      return undefined;
    }
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [active]);
  return now;
}

/**
 * Provider thinking for one step. While the step thinks, the panel opens as a
 * short window that follows the live text; when thinking ends it collapses to
 * a "Thought for …" line. The reader can open it at any time for the full
 * text, and a manual toggle is never overridden by the automatic behaviour.
 */
export function ThinkingBlock({
  text,
  tokens = null,
  thinking = false,
  durationMs = null,
  thinkingSince = null,
  pinKey = null,
  truncated = false,
  originalChars = null,
}: ThinkingBlockProps) {
  const { t, formatNumber } = useI18n();
  const [panel, dispatch] = useReducer(
    thinkingPanelReducer,
    undefined,
    () => initialThinkingPanel(thinking, recallThinkingPin(pinKey)),
  );
  const bodyId = useId();
  const buttonId = useId();
  const bodyRef = useRef<HTMLDivElement | null>(null);
  const followRef = useRef(true);
  const now = useSecondTicker(thinking && thinkingSince !== null);

  useEffect(() => {
    dispatch({ type: "phase", thinking });
  }, [thinking]);

  const mode = thinkingBodyMode(panel, thinking);

  useLayoutEffect(() => {
    if (mode !== "live") {
      followRef.current = true;
      return;
    }
    const body = bodyRef.current;
    if (body && followRef.current) {
      body.scrollTop = body.scrollHeight;
    }
  }, [mode, text]);

  if (text.trim().length === 0) {
    return null;
  }

  const elapsed = reasoningElapsedMs(
    { reasoningMs: durationMs ?? 0, reasoningSince: thinkingSince },
    now,
  );
  let label: string;
  if (thinking) {
    label = t("chat.streaming.thinking");
  } else if (elapsed > 0) {
    label = t("chat.assistant.thoughtFor", {
      duration: formatDuration(elapsed, t),
    });
  } else {
    label = t("chat.assistant.thinking");
  }

  const toggle = () => {
    rememberThinkingPin(pinKey, !panel.open);
    dispatch({ type: "toggle" });
  };

  return (
    <div
      className="chat-thinking"
      data-state={panel.open ? "open" : "closed"}
      data-live={thinking ? "true" : undefined}
    >
      <button
        type="button"
        id={buttonId}
        className="chat-thinking__summary"
        aria-expanded={panel.open}
        aria-controls={bodyId}
        onClick={toggle}
      >
        <span className="chat-thinking__chevron" aria-hidden="true">
          <Icon name="chevron-right" size={11} />
        </span>
        {thinking ? <span className="chat-pulse" aria-hidden="true" /> : null}
        <span className="chat-thinking__label">{label}</span>
        {thinking && elapsed >= 1000 ? (
          <span className="chat-thinking__meta">
            {formatDuration(elapsed, t)}
          </span>
        ) : null}
        {tokens !== null && tokens > 0 ? (
          <span className="chat-thinking__meta">
            {t("chat.assistant.thinkingTokens", {
              count: formatNumber(tokens),
            })}
          </span>
        ) : null}
      </button>
      <div className="chat-thinking__panel" inert={!panel.open}>
        <div className="chat-thinking__clip">
          <div
            ref={bodyRef}
            id={bodyId}
            role="region"
            aria-labelledby={buttonId}
            className="chat-thinking__body"
            data-mode={mode}
            tabIndex={panel.open ? 0 : -1}
            onScroll={(event) => {
              if (mode === "live") {
                followRef.current = isNearBottom(
                  event.currentTarget,
                  FOLLOW_THRESHOLD_PX,
                );
              }
            }}
          >
            {text}
            {truncated ? (
              <p className="chat-thinking__truncated" role="note">
                {truncationNote(text, originalChars, t, formatNumber)}
              </p>
            ) : null}
          </div>
        </div>
      </div>
    </div>
  );
}
