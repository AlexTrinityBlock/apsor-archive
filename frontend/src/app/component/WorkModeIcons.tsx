import type { CSSProperties, SVGProps } from "react";

/**
 * Work-mode graph icons. In work mode these replace the librarian portraits:
 * the brand seal and tab icon, the author mark on each reply, and the lore
 * trace header.
 *
 * Each icon is a small knowledge graph drawn on one shared grid: a 24 × 24
 * viewBox, a 1.5 stroke with round caps and joins, and `currentColor`.
 * Hierarchy comes from the node style: hollow nodes are records, filled nodes
 * are links and leaves, and one ringed "core" node per icon is the thing that
 * matters, its centre dot the only colour (`--work-icon-accent`, the seal
 * accent). Secondary edges and nodes drop to a lighter tone through opacity.
 * Glyphs keep to five or six nodes on the half-pixel grid so they stay legible
 * from 12 px upwards. Edges are computed from node centres and stop at each
 * ring, so a glyph is defined purely as a graph. The family lies along the
 * reading direction like small living things rather than rising like trees:
 * the marks are wider than tall and come alive from left to right.
 */
export type WorkIconName = "archive-core" | "grounded-answer" | "memory-constellation";

/** `hollow` is a record, `solid` a link or leaf, `core` the ringed focus node. */
export type GraphNodeKind = "hollow" | "solid" | "core";

export interface GraphNode {
  readonly x: number;
  readonly y: number;
  /** Outer radius: the ring for `hollow` and `core`, the disc for `solid`. */
  readonly r: number;
  readonly kind: GraphNodeKind;
  /** Draw the node in the secondary tone. */
  readonly faint?: boolean;
}

/** An edge between two node indexes; `faint` draws it in the secondary tone. */
export type GraphEdge = readonly [from: number, to: number, tone?: "faint"];

export interface Glyph {
  readonly nodes: readonly GraphNode[];
  readonly edges: readonly GraphEdge[];
  /** Optional faint growth ring around the core node, as `[nodeIndex, r]`. */
  readonly halo?: readonly [node: number, r: number];
}

export const WORK_ICON_STROKE = 1.5;
/** Opacity of secondary edges, nodes, and the halo. */
export const WORK_ICON_FAINT = 0.42;
/** The core node's centre dot, as a share of its ring radius. */
const CORE_DOT_RATIO = 0.44;
/** A small gap between an edge's end and the node ring it meets. */
const EDGE_GAP = 0.35;

export const WORK_GLYPHS: Readonly<Record<WorkIconName, Glyph>> = {
  // The archive as a small living creature traced in nodes, swimming to the
  // right: the ringed core is its heart and eye, two feelers reach ahead of
  // it, and a sinuous spine of records tapers behind it into a faint tail,
  // the newest memory still forming. It lies along the reading direction,
  // wider than tall, instead of rising like a tree.
  "archive-core": {
    nodes: [
      { x: 16.5, y: 12, r: 2.75, kind: "core" }, // 0 heart and eye
      { x: 10.5, y: 15.5, r: 1.75, kind: "hollow" }, // 1 spine
      { x: 5, y: 11, r: 1.5, kind: "hollow" }, // 2 spine
      { x: 2, y: 14.5, r: 1, kind: "solid", faint: true }, // 3 forming tail
      { x: 21.5, y: 7.5, r: 1.25, kind: "solid" }, // 4 upper feeler
      { x: 21.5, y: 16.5, r: 1.25, kind: "solid" }, // 5 lower feeler
    ],
    edges: [
      [3, 2, "faint"],
      [2, 1],
      [1, 0],
      [0, 4],
      [0, 5],
    ],
  },
  // Grounded answer: cited sources, two of them joined through one link
  // node, converge on the ringed answer. The faint edge between two sources
  // marks that they were read together.
  "grounded-answer": {
    nodes: [
      { x: 17.5, y: 13, r: 3, kind: "core" }, // 0 answer
      { x: 4.5, y: 5.5, r: 1.75, kind: "hollow" }, // 1 source
      { x: 4.5, y: 19.5, r: 1.75, kind: "hollow" }, // 2 source
      { x: 13, y: 4, r: 1.5, kind: "hollow" }, // 3 source
      { x: 9.5, y: 13, r: 1.25, kind: "solid" }, // 4 link
    ],
    edges: [
      [1, 4],
      [2, 4],
      [4, 0],
      [3, 0],
      [1, 3, "faint"],
    ],
  },
  // Memory as a constellation: recollections strung on a faint arc that
  // sweeps over the remembered core from one side to the other, whose glow
  // (the halo) every strong edge reaches for. Like the archive mark it lies
  // wide rather than tall.
  "memory-constellation": {
    nodes: [
      { x: 11.5, y: 12.5, r: 2.25, kind: "core" }, // 0 remembered core
      { x: 3, y: 14.5, r: 1.5, kind: "hollow" }, // 1
      { x: 6, y: 7, r: 1.1, kind: "solid", faint: true }, // 2
      { x: 14, y: 5.5, r: 1.1, kind: "solid", faint: true }, // 3
      { x: 20.5, y: 9.5, r: 1.75, kind: "hollow" }, // 4
      { x: 18, y: 18, r: 1.25, kind: "solid" }, // 5
    ],
    edges: [
      [1, 0],
      [0, 4],
      [0, 5],
      [1, 2, "faint"],
      [2, 3, "faint"],
      [3, 4, "faint"],
    ],
    halo: [0, 4.25],
  },
};

/** A drawable segment, already trimmed to the node rings it connects. */
export interface GlyphLine {
  readonly x1: number;
  readonly y1: number;
  readonly x2: number;
  readonly y2: number;
  readonly faint: boolean;
}

/** A drawable circle: a stroked ring, a filled disc, or the accent dot. */
export interface GlyphCircle {
  readonly cx: number;
  readonly cy: number;
  readonly r: number;
  readonly paint: "ring" | "disc" | "accent" | "halo";
  readonly faint: boolean;
}

export interface GlyphPrimitives {
  readonly lines: readonly GlyphLine[];
  readonly circles: readonly GlyphCircle[];
}

const round = (value: number): number => Math.round(value * 100) / 100;

/** How far from a node's centre an edge should stop. */
function edgeInset(node: GraphNode, halo: number | null): number {
  if (halo !== null) {
    return halo + EDGE_GAP;
  }
  return node.kind === "solid" ? node.r * 0.5 : node.r + EDGE_GAP;
}

/**
 * Flatten a glyph into SVG primitives. Edges stop just short of hollow and
 * core rings so every node reads as a clean circle, while they run into solid
 * discs, and always run left to right. Shared by the React icon and the
 * standalone favicon document.
 */
export function glyphPrimitives(glyph: Glyph): GlyphPrimitives {
  const lines: GlyphLine[] = [];
  const haloOf = (index: number): number | null =>
    glyph.halo && glyph.halo[0] === index ? glyph.halo[1] : null;
  for (const [first, second, tone] of glyph.edges) {
    // Orient every edge left to right so the draw-in flows with the reading
    // direction, the way the creature swims.
    const swap = glyph.nodes[second].x < glyph.nodes[first].x;
    const from = swap ? second : first;
    const to = swap ? first : second;
    const a = glyph.nodes[from];
    const b = glyph.nodes[to];
    const length = Math.hypot(b.x - a.x, b.y - a.y);
    const ux = (b.x - a.x) / length;
    const uy = (b.y - a.y) / length;
    const startInset = edgeInset(a, haloOf(from));
    const endInset = edgeInset(b, haloOf(to));
    lines.push({
      x1: round(a.x + ux * startInset),
      y1: round(a.y + uy * startInset),
      x2: round(b.x - ux * endInset),
      y2: round(b.y - uy * endInset),
      faint: tone === "faint",
    });
  }
  const circles: GlyphCircle[] = [];
  if (glyph.halo) {
    const [index, r] = glyph.halo;
    const core = glyph.nodes[index];
    circles.push({ cx: core.x, cy: core.y, r, paint: "halo", faint: true });
  }
  for (const node of glyph.nodes) {
    const faint = node.faint === true;
    if (node.kind === "solid") {
      circles.push({ cx: node.x, cy: node.y, r: node.r, paint: "disc", faint });
      continue;
    }
    circles.push({ cx: node.x, cy: node.y, r: node.r, paint: "ring", faint });
    if (node.kind === "core") {
      circles.push({
        cx: node.x,
        cy: node.y,
        r: round(node.r * CORE_DOT_RATIO),
        paint: "accent",
        faint,
      });
    }
  }
  return { lines, circles };
}

const CIRCLE_CLASS: Readonly<Record<GlyphCircle["paint"], string>> = {
  ring: "work-icon__node",
  disc: "work-icon__node",
  accent: "work-icon__core",
  halo: "work-icon__halo",
};

export interface WorkIconProps extends Omit<SVGProps<SVGSVGElement>, "name"> {
  readonly name: WorkIconName;
  readonly size?: number;
}

/** Draw-in stagger per viewBox unit, so a glyph comes alive from left to right. */
const DELAY_PER_UNIT_MS = 12;

/** The `--work-icon-delay` custom property for an element starting at `x`. */
function delayStyle(x: number): CSSProperties {
  return { "--work-icon-delay": `${Math.round(Math.max(0, x) * DELAY_PER_UNIT_MS)}ms` } as CSSProperties;
}

/** One work-mode graph icon. Decorative: the adjacent text carries the name. */
export function WorkIcon({ name, size = 20, className, ...rest }: WorkIconProps) {
  const { lines, circles } = glyphPrimitives(WORK_GLYPHS[name]);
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
      {lines.map((line) => (
        <line
          key={`${line.x1},${line.y1},${line.x2},${line.y2}`}
          className="work-icon__edge"
          x1={line.x1}
          y1={line.y1}
          x2={line.x2}
          y2={line.y2}
          pathLength={1}
          style={delayStyle(line.x1)}
          strokeOpacity={line.faint ? WORK_ICON_FAINT : undefined}
        />
      ))}
      {circles.map((circle) => (
        <circle
          key={`${circle.paint}-${circle.cx}-${circle.cy}`}
          className={CIRCLE_CLASS[circle.paint]}
          cx={circle.cx}
          cy={circle.cy}
          r={circle.r}
          fill={circle.paint === "disc" || circle.paint === "accent" ? "currentColor" : undefined}
          stroke={circle.paint === "disc" || circle.paint === "accent" ? "none" : undefined}
          opacity={circle.faint ? WORK_ICON_FAINT : undefined}
          style={delayStyle(circle.cx - circle.r)}
        />
      ))}
    </svg>
  );
}

/** The seal accent and paper/ink token values, for the CSS-less favicon. */
const FAVICON_INK = "#1c1c1a";
const FAVICON_PAPER = "#f0efeb";
const FAVICON_ACCENT = "#c84b31";
/** The tab icon's heavier stroke, so the thin creature survives a 16 px tab. */
const FAVICON_STROKE = 2;

/**
 * The archive-core glyph as a standalone SVG document for the browser tab
 * icon. A favicon cannot read CSS tokens, so it carries the light and dark
 * token values (`--mono-ink` / `--mono-paper`, `--accent-seal`) and switches
 * on the OS scheme. The tab icon is drawn slightly heavier so it survives the
 * 16 px tab strip.
 */
export function workFaviconSvg(): string {
  const { lines, circles } = glyphPrimitives(WORK_GLYPHS["archive-core"]);
  const faint = `stroke-opacity="${WORK_ICON_FAINT}"`;
  const edges = lines
    .map((l) => {
      const tone = l.faint ? " " + faint : "";
      return `<line x1="${l.x1}" y1="${l.y1}" x2="${l.x2}" y2="${l.y2}"${tone}/>`;
    })
    .join("");
  const nodes = circles
    .map((c) => {
      const opacity = c.faint ? ` opacity="${WORK_ICON_FAINT}"` : "";
      const base = `cx="${c.cx}" cy="${c.cy}" r="${c.r}"`;
      if (c.paint === "accent") {
        return `<circle ${base} class="a" stroke="none"/>`;
      }
      if (c.paint === "disc") {
        return `<circle ${base} fill="currentColor" stroke="none"${opacity}/>`;
      }
      return `<circle ${base}${opacity}/>`;
    })
    .join("");
  return (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">' +
    `<style>.b{fill:${FAVICON_PAPER}}.g{color:${FAVICON_INK}}.a{fill:${FAVICON_ACCENT}}` +
    `@media (prefers-color-scheme:dark){.b{fill:${FAVICON_INK}}.g{color:${FAVICON_PAPER}}}</style>` +
    '<rect class="b" width="24" height="24" rx="5"/>' +
    `<g class="g" fill="none" stroke="currentColor" stroke-width="${FAVICON_STROKE}" ` +
    'stroke-linecap="round" stroke-linejoin="round">' +
    edges +
    nodes +
    "</g></svg>"
  );
}

/** `data:` URL form of {@link workFaviconSvg}. */
export function workFaviconHref(): string {
  return `data:image/svg+xml,${encodeURIComponent(workFaviconSvg())}`;
}
