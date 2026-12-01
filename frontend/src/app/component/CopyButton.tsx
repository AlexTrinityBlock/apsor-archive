import {
  useEffect,
  useState,
  type KeyboardEvent,
  type MouseEvent,
} from "react";

import { useI18n } from "../i18n";
import { Icon } from "./Icon";
import { useToast } from "./Toast";

/** How long the check mark and "Copied" label stay after a successful copy. */
export const COPIED_FEEDBACK_MS = 1_600;

/** The one icon size every copy control in the app uses. */
export const COPY_ICON_SIZE = 13;

interface CopyButtonProps {
  readonly value: string;
  readonly label?: string;
  readonly title?: string;
  readonly className?: string;
  readonly disabled?: boolean;
  readonly iconOnly?: boolean;
  /**
   * Runs when neither clipboard path copied the text, before the error
   * toast; a long-text block uses it to select its text for a manual copy.
   */
  readonly onFailed?: () => void;
  /** Error toast override, for example one that says the text is selected. */
  readonly failedMessage?: string;
}

/**
 * Writes text to the clipboard, falling back to a hidden textarea and
 * `execCommand("copy")` where the async Clipboard API is missing or the page
 * is not a secure context. Rejects when neither path copied the text.
 */
export async function writeClipboard(value: string): Promise<void> {
  if (
    typeof navigator !== "undefined" &&
    navigator.clipboard &&
    window.isSecureContext
  ) {
    try {
      await navigator.clipboard.writeText(value);
      return;
    } catch {
      // A denied permission or an unfocused document still gets the fallback.
    }
  }
  const area = document.createElement("textarea");
  area.value = value;
  area.setAttribute("readonly", "");
  area.style.position = "fixed";
  area.style.top = "-1000px";
  area.style.opacity = "0";
  // 16px keeps iOS Safari from zooming the page while the textarea is focused.
  area.style.fontSize = "16px";
  document.body.appendChild(area);
  area.select();
  // iOS Safari ignores select() on a readonly field without an explicit range.
  area.setSelectionRange?.(0, value.length);
  let copied = false;
  try {
    copied = document.execCommand("copy");
  } finally {
    area.remove();
  }
  if (!copied) {
    throw new Error("The browser rejected the copy command.");
  }
}

/**
 * Selects all text inside `node` so a reader can copy it by hand when the
 * browser refuses both clipboard paths. Returns whether a selection was made.
 */
export function selectNodeText(
  node: Node | null,
  selection: Pick<Selection, "removeAllRanges" | "selectAllChildren"> | null =
    typeof window !== "undefined" && typeof window.getSelection === "function"
      ? window.getSelection()
      : null,
): boolean {
  if (!node || !selection) {
    return false;
  }
  selection.removeAllRanges();
  selection.selectAllChildren(node);
  return true;
}

/**
 * Keeps a copy click inside the button: a copy control often sits on a card,
 * row, or summary that opens or navigates on click, and copying must not do
 * either.
 */
export function isolateCopyClick(
  event: Pick<MouseEvent, "stopPropagation" | "preventDefault">,
): void {
  event.stopPropagation();
  event.preventDefault();
}

/**
 * Keeps Enter and Space on the button from reaching a parent's keyboard
 * activation handler. Other keys (Escape, Tab) still propagate, so dialogs and
 * focus management keep working.
 */
export function isolateCopyKey(
  event: Pick<KeyboardEvent, "key" | "stopPropagation">,
): void {
  if (event.key === "Enter" || event.key === " ") {
    event.stopPropagation();
  }
}

/**
 * The app's only clipboard control: one icon, one size, one tooltip pattern,
 * and one Copied state for every copy action.
 *
 * The label stays available to screen readers even in icon-only mode, a
 * polite live region announces success, and failure raises an error toast.
 * The fallback keeps copying usable in older or non-secure browser contexts.
 */
export function CopyButton({
  value,
  label,
  title,
  className,
  disabled = false,
  iconOnly = false,
  onFailed,
  failedMessage,
}: CopyButtonProps) {
  const { t } = useI18n();
  const toast = useToast();
  const [copied, setCopied] = useState(false);
  const resolvedLabel = label ?? t("core.copy.copy");
  const unavailable = disabled || value.length === 0;

  useEffect(() => {
    if (!copied) {
      return;
    }
    const timer = window.setTimeout(() => setCopied(false), COPIED_FEEDBACK_MS);
    return () => window.clearTimeout(timer);
  }, [copied]);

  const copy = async () => {
    if (unavailable) {
      return;
    }
    try {
      await writeClipboard(value);
      setCopied(true);
      toast.success(t("core.copy.copiedToast"));
    } catch {
      setCopied(false);
      onFailed?.();
      toast.error(failedMessage ?? t("core.copy.failed"));
    }
  };

  return (
    <button
      type="button"
      className={[
        "copy-button",
        iconOnly ? "is-icon-only" : null,
        copied ? "is-copied" : null,
        className,
      ]
        .filter(Boolean)
        .join(" ")}
      onClick={(event) => {
        isolateCopyClick(event);
        void copy();
      }}
      onKeyDown={isolateCopyKey}
      disabled={unavailable}
      title={copied ? t("core.copy.copied") : (title ?? resolvedLabel)}
      aria-label={resolvedLabel}
    >
      <Icon name={copied ? "check" : "copy"} size={COPY_ICON_SIZE} />
      {iconOnly ? (
        <span className="visually-hidden" aria-live="polite">
          {copied ? t("core.copy.copied") : ""}
        </span>
      ) : (
        <span aria-live="polite">
          {copied ? t("core.copy.copied") : resolvedLabel}
        </span>
      )}
    </button>
  );
}
