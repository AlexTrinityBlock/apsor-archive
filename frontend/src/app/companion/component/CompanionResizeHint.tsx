import { useI18n } from "../../i18n";
import type { PointerKind } from "../gesture";

interface CompanionResizeHintProps {
  /** What last pointed at the figure; null before any pointer (keyboard). */
  readonly pointer: PointerKind | null;
  readonly onDismiss: () => void;
}

function touchOnly(pointer: PointerKind | null): boolean {
  if (pointer !== null) {
    return pointer === "touch";
  }
  try {
    return window.matchMedia("(hover: none)").matches;
  } catch {
    return false;
  }
}

/** One-time coach bubble that teaches the resize gestures. */
export function CompanionResizeHint({ pointer, onDismiss }: CompanionResizeHintProps) {
  const { t } = useI18n();
  const key = touchOnly(pointer)
    ? "companion.overlay.resize.coachTouch"
    : "companion.overlay.resize.coach";
  return (
    <div className="companion-coach" role="note">
      <p>{t(key)}</p>
      <button
        type="button"
        className="companion-coach__dismiss"
        onPointerDown={(event) => event.stopPropagation()}
        onClick={onDismiss}
      >
        {t("companion.overlay.resize.coachDismiss")}
      </button>
    </div>
  );
}
