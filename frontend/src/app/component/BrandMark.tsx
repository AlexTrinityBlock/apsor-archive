import { useState } from "react";

import { useWorkMode } from "../hook/useWorkMode";
import { TreeMark } from "./TreeMark";
import { WorkIcon } from "./WorkModeIcons";

interface BrandMarkProps {
  readonly size: number;
}

/** The work-mode glyph fills about two thirds of the round seal. */
const WORK_MARK_RATIO = 0.68;

/**
 * The app's brand mark: the flagship librarian's compressed head portrait
 * (`/icon-192.png`, the same art as the favicon). Decorative — the visible
 * product name beside it is the accessible label. Falls back to the older
 * tree mark if the icon cannot load, so the shell never shows a broken image.
 * In work mode it is the archive-core line mark instead of the portrait.
 */
export function BrandMark({ size }: BrandMarkProps) {
  const workMode = useWorkMode();
  return <BrandMarkView size={size} workMode={workMode} />;
}

/** Pure view, so tests can render either state without browser storage. */
export function BrandMarkView({ size, workMode }: BrandMarkProps & { readonly workMode: boolean }) {
  const [failed, setFailed] = useState(false);
  if (workMode) {
    return (
      <WorkIcon
        name="archive-core"
        size={Math.round(size * WORK_MARK_RATIO)}
        className="brand-mark-work"
      />
    );
  }
  if (failed) {
    return <TreeMark size={size} />;
  }
  return (
    <img
      className="brand-mark"
      src="/icon-192.png"
      alt=""
      width={size}
      height={size}
      decoding="async"
      draggable={false}
      onError={() => setFailed(true)}
    />
  );
}
