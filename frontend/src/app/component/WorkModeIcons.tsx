import type { SVGProps } from "react";

/**
 * Work-mode line icons. In work mode these replace the librarian portraits:
 * the brand seal, the author mark on each reply, and the lore trace header.
 *
 * One visual language ties them together: a 24 × 24 grid, a 1.5 stroke with
 * round caps and joins, `currentColor`, and three motifs from the archive
 * itself: growth rings inside a circuit seal (the archive core), many sources
 * converging on one node (a grounded answer), and stacked strata with a
 * linked node (memory). Small filled dots mark nodes so the glyphs stay
 * legible at 13–20 px.
 */
export type WorkIconName = "archive-core" | "grounded-answer" | "memory-strata";

interface Glyph {
  /** Stroked path data. */
  readonly strokes: readonly string[];
  /** Filled node dots as `[cx, cy, r]`. */
  readonly dots: readonly (readonly [number, number, number])[];
}

export const WORK_ICON_STROKE = 1.5;

export const WORK_GLYPHS: Readonly<Record<WorkIconName, Glyph>> = {
  // A circuit seal with pins, holding the archive's growth ring; the ring's
  // trunk runs down through the seal as its one output trace, the TreeMark
  // (rings crossed by a trunk) redrawn as a chip.
  "archive-core": {
    strokes: [
      "M8.2 5h7.6A3.2 3.2 0 0 1 19 8.2v7.6a3.2 3.2 0 0 1-3.2 3.2H8.2A3.2 3.2 0 0 1 5 15.8V8.2A3.2 3.2 0 0 1 8.2 5Z",
      "M9.5 2.5V5M14.5 2.5V5M2.5 9.5H5M2.5 14.5H5M19 9.5h2.5M19 14.5h2.5",
      "M15.1 11.4a3.1 3.1 0 1 1-6.2 0 3.1 3.1 0 0 1 6.2 0Z",
      "M12 14.5v7",
    ],
    dots: [[12, 11.4, 1.05]],
  },
  // Three cited sources converge on one answer node.
  "grounded-answer": {
    strokes: [
      "M3.5 6.5h4.5M3.5 12h4.5M3.5 17.5h4.5",
      "M8 6.5c3 0 3.6 3.4 6.4 4.6M8 12h6M8 17.5c3 0 3.6-3.4 6.4-4.6",
      "M19.2 12a2.4 2.4 0 1 1-4.8 0 2.4 2.4 0 0 1 4.8 0Z",
      "M19.2 12h1.3",
    ],
    dots: [[16.8, 12, 0.85]],
  },
  // Memory as strata: stacked layers, the top one holding a linked node.
  "memory-strata": {
    strokes: [
      "M12 3.8 20 8l-8 4.2L4 8Z",
      "M4 12l8 4.2 8-4.2",
      "M4 16l8 4.2 8-4.2",
    ],
    dots: [[12, 8, 1]],
  },
};

export interface WorkIconProps extends Omit<SVGProps<SVGSVGElement>, "name"> {
  readonly name: WorkIconName;
  readonly size?: number;
}

/** One work-mode line icon. Decorative: the adjacent text carries the name. */
export function WorkIcon({ name, size = 20, className, ...rest }: WorkIconProps) {
  const glyph = WORK_GLYPHS[name];
  return (
    <svg
      xmlns="http://www.w3.org/2000/svg"
      viewBox="0 0 24 24"
      width={size}
      height={size}
      fill="none"
      stroke="currentColor"
      strokeWidth={WORK_ICON_STROKE}
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      focusable="false"
      data-work-icon={name}
      className={className ? `icon work-icon ${className}` : "icon work-icon"}
      {...rest}
    >
      {glyph.strokes.map((d) => (
        <path key={d} d={d} />
      ))}
      {glyph.dots.map(([cx, cy, r]) => (
        <circle key={`${cx}-${cy}`} cx={cx} cy={cy} r={r} fill="currentColor" stroke="none" />
      ))}
    </svg>
  );
}

/**
 * The archive-core glyph as a standalone SVG document for the browser tab
 * icon. A favicon cannot read CSS tokens, so it carries the light and dark
 * token values (`--mono-ink` / `--mono-paper`) and switches on the OS scheme.
 */
export function workFaviconSvg(): string {
  const glyph = WORK_GLYPHS["archive-core"];
  const paths = glyph.strokes.map((d) => `<path d="${d}"/>`).join("");
  const dots = glyph.dots
    .map(([cx, cy, r]) => `<circle cx="${cx}" cy="${cy}" r="${r}" fill="currentColor" stroke="none"/>`)
    .join("");
  return (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">' +
    "<style>.b{fill:#f0efeb}.g{color:#1c1c1a}" +
    "@media (prefers-color-scheme:dark){.b{fill:#1c1c1a}.g{color:#f0efeb}}</style>" +
    '<rect class="b" width="24" height="24" rx="5"/>' +
    `<g class="g" fill="none" stroke="currentColor" stroke-width="${WORK_ICON_STROKE}" ` +
    'stroke-linecap="round" stroke-linejoin="round">' +
    paths +
    dots +
    "</g></svg>"
  );
}

/** `data:` URL form of {@link workFaviconSvg}. */
export function workFaviconHref(): string {
  return `data:image/svg+xml,${encodeURIComponent(workFaviconSvg())}`;
}
