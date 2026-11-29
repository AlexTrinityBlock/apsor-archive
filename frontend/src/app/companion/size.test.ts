// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";

import type { LayoutContext } from "./layout";
import {
  ART,
  DESKTOP_FULL_HEIGHT,
  DESKTOP_RANGE as DESKTOP_STABLE_RANGE,
  desktopHeightCap,
  detentsFor,
  displayLevel,
  effectiveLevel,
  figureForLevel,
  fittedFigure,
  READABLE_FIGURE,
  gripLevel,
  heightForLevel,
  levelForHeight,
  magnetize,
  pinchLevel,
  presetForLevel,
  readScale,
  readoutFor,
  rubberBand,
  sizeRange,
  stepLevel,
  toggleFull,
  visibleLevel,
  wheelLevel,
  type Detent,
  type SizeRange,
} from "./size";

const desktop: LayoutContext = {
  viewport: { width: 1280, height: 800 },
  panel: { left: 230, top: 60, width: 1050, height: 740 },
  composer: { left: 250, top: 700, width: 1010, height: 90 },
  column: { left: 305, top: 80, width: 900, height: 600 },
  content: { left: 230, top: 0, width: 1050, height: 800 },
};

const phone: LayoutContext = {
  viewport: { width: 390, height: 844 },
  panel: { left: 0, top: 56, width: 390, height: 788 },
  composer: { left: 0, top: 740, width: 390, height: 100 },
  column: { left: 12, top: 60, width: 366, height: 660 },
  content: { left: 0, top: 0, width: 390, height: 844 },
};

const DESKTOP_RANGE: SizeRange = { minHeight: 222, maxHeight: 576, fitLevel: null, resizable: true };

describe("size range", () => {
  test("desktop spans compact to a fixed Full, whatever the layout", () => {
    const range = sizeRange("desktop", desktop);
    expect(range.minHeight).toBe(222);
    expect(range.maxHeight).toBe(DESKTOP_FULL_HEIGHT);
    expect(DESKTOP_FULL_HEIGHT).toBeLessThanOrEqual(ART.height);
    expect(range.resizable).toBe(true);
    expect(range.fitLevel).toBeNull();
  });

  test("tablets span compact to the native art height", () => {
    const tablet = { ...desktop, viewport: { width: 960, height: 1200 } };
    const range = sizeRange("tablet", { ...tablet, content: { left: 0, top: 0, width: 960, height: 1200 } });
    expect(range.minHeight).toBe(186);
    expect(range.maxHeight).toBe(576);
  });

  test("phones are capped by width", () => {
    const range = sizeRange("phone", phone);
    expect(range.minHeight).toBe(144);
    expect(range.maxHeight).toBe(292);
  });

  test("short tablet windows are capped by height", () => {
    const short = { ...phone, viewport: { width: 800, height: 560 }, composer: null, content: null };
    const range = sizeRange("tablet", short);
    expect(range.maxHeight).toBe(560 - 6 - 64 - 20);
  });

  test("no room means not resizable (tablet)", () => {
    const tiny = { ...phone, viewport: { width: 800, height: 280 }, composer: null, content: null };
    expect(sizeRange("tablet", tiny).resizable).toBe(false);
  });
});

describe("level ↔ height", () => {
  test("log interpolation between the ends", () => {
    expect(heightForLevel(0, DESKTOP_RANGE)).toBeCloseTo(222, 6);
    expect(heightForLevel(1, DESKTOP_RANGE)).toBeCloseTo(576, 6);
    expect(heightForLevel(0.5, DESKTOP_RANGE)).toBeCloseTo(Math.sqrt(222 * 576), 6);
  });

  test("levelForHeight is the inverse", () => {
    for (const level of [0, 0.2, 0.5, 0.83, 1]) {
      expect(levelForHeight(heightForLevel(level, DESKTOP_RANGE), DESKTOP_RANGE)).toBeCloseTo(level, 9);
    }
  });

  test("figures keep 2:3", () => {
    const figure = figureForLevel(0.5, DESKTOP_RANGE);
    expect(figure.height).toBe(358);
    expect(figure.width).toBe(Math.round((358 * 2) / 3));
  });
});

describe("magnets", () => {
  const detents: readonly Detent[] = detentsFor(DESKTOP_RANGE);
  const medium = detents.find((detent) => detent.id === "medium") ?? null;

  test("engage near a preset and hold with hysteresis", () => {
    expect(magnetize(0.47, detents, null).snapped?.id).toBe("medium");
    expect(magnetize(0.47, detents, null).level).toBe(0.5);
    expect(magnetize(0.43, detents, medium).snapped?.id).toBe("medium");
    expect(magnetize(0.41, detents, medium).snapped).toBeNull();
    expect(magnetize(0.3, detents, null)).toEqual({ level: 0.3, snapped: null });
  });

  test("the fit magnet only appears inside its window", () => {
    expect(detentsFor({ ...DESKTOP_RANGE, fitLevel: 0.3 }).map((d) => d.id)).toContain("fit");
    expect(detentsFor(DESKTOP_RANGE).map((d) => d.id)).not.toContain("fit");
  });

  test("rubber band past the ends", () => {
    expect(rubberBand(5)).toBeCloseTo(1.12, 9);
    expect(rubberBand(-0.2)).toBeCloseTo(-0.05, 9);
    expect(rubberBand(0.4)).toBeCloseTo(0.4, 9);
    expect(displayLevel(1.2, detents, null, true).level).toBeCloseTo(1.05, 9);
    expect(displayLevel(1.2, detents, null, false).level).toBe(1);
    expect(displayLevel(1.2, detents, null, true).snapped?.id).toBe("full");
  });
});

describe("gestures to levels", () => {
  test("grip: up and inward grows, mirrored when docked left", () => {
    const start = heightForLevel(0.5, DESKTOP_RANGE);
    expect(gripLevel(start, DESKTOP_RANGE, -40, -60, false)).toBeGreaterThan(0.5);
    expect(gripLevel(start, DESKTOP_RANGE, 40, 60, false)).toBeLessThan(0.5);
    expect(gripLevel(start, DESKTOP_RANGE, 40, -60, true)).toBeCloseTo(
      gripLevel(start, DESKTOP_RANGE, -40, -60, false),
      9,
    );
  });

  test("pinch: double the distance, double the height", () => {
    const start = 222;
    const level = pinchLevel(start, DESKTOP_RANGE, 2);
    expect(heightForLevel(level, DESKTOP_RANGE)).toBeCloseTo(444, 6);
  });

  test("wheel: negative delta grows; line and page modes normalise", () => {
    expect(wheelLevel(0.5, DESKTOP_RANGE, -100, 0, 800)).toBeGreaterThan(0.5);
    expect(wheelLevel(0.5, DESKTOP_RANGE, 100, 0, 800)).toBeLessThan(0.5);
    expect(wheelLevel(0.5, DESKTOP_RANGE, -3, 1, 800)).toBeCloseTo(
      wheelLevel(0.5, DESKTOP_RANGE, -48, 0, 800),
      9,
    );
    expect(wheelLevel(0.5, DESKTOP_RANGE, -10_000, 0, 800)).toBe(1);
  });

  test("keyboard steps and jumps", () => {
    const detents = detentsFor(DESKTOP_RANGE);
    expect(stepLevel(0.5, 1, false, detents)).toBeCloseTo(0.6, 9);
    expect(stepLevel(0.95, 1, false, detents)).toBe(1);
    expect(stepLevel(0.5, 1, true, detents)).toBe(1);
    expect(stepLevel(0.2, 1, true, detents)).toBe(0.5);
    expect(stepLevel(0.5, -1, true, detents)).toBe(0);
  });

  test("double-click toggles Full and back", () => {
    expect(toggleFull(0.3, null)).toEqual({ level: 1, lastNonFull: 0.3 });
    expect(toggleFull(1, 0.3)).toEqual({ level: 0.3, lastNonFull: 0.3 });
    expect(toggleFull(1, null).level).toBe(0.5);
  });
});

describe("presets and storage", () => {
  test("preset boundaries", () => {
    expect(presetForLevel(0.1)).toBe("compact");
    expect(presetForLevel(0.25)).toBe("medium");
    expect(presetForLevel(0.749)).toBe("medium");
    expect(presetForLevel(0.75)).toBe("full");
  });

  test("a stored scale wins over the preset", () => {
    expect(effectiveLevel(0.33, "full")).toBeCloseTo(0.33, 9);
    expect(effectiveLevel(null, "medium")).toBe(0.5);
    expect(effectiveLevel(null, "compact")).toBe(0);
  });

  test("readScale validates and clamps", () => {
    expect(readScale(Number.NaN)).toBeNull();
    expect(readScale("0.5")).toBeNull();
    expect(readScale(Number.POSITIVE_INFINITY)).toBeNull();
    expect(readScale(1.7)).toBe(1);
    expect(readScale(0.12345)).toBeCloseTo(0.123, 9);
  });

  test("readout names snapped presets, otherwise a percentage", () => {
    const detents = detentsFor(DESKTOP_RANGE);
    const medium = detents.find((detent) => detent.id === "medium") ?? null;
    expect(readoutFor(0.5, medium, DESKTOP_RANGE)).toEqual({
      labelKey: "companion.size.medium",
      percent: Math.round((Math.sqrt(222 * 576) / 576) * 100),
    });
    expect(readoutFor(1, null, DESKTOP_RANGE)).toEqual({ labelKey: null, percent: 100 });
  });
});

describe("fitted figure (derived, never persisted)", () => {
  const keyboard: LayoutContext = {
    ...phone,
    visible: { top: 0, bottom: 500 },
    composer: { left: 0, top: 400, width: 390, height: 100 },
  };

  test("keyboard 844 → 500 → 844: the chosen level maps back to the exact size", () => {
    const level = 1;
    const open = figureForLevel(level, sizeRange("phone", phone));
    const shrunk = figureForLevel(level, sizeRange("phone", keyboard));
    const closed = figureForLevel(level, sizeRange("phone", phone));
    expect(shrunk.height).toBeLessThanOrEqual(open.height);
    expect(shrunk.height).toBeGreaterThanOrEqual(READABLE_FIGURE.height);
    expect(closed).toEqual(open);
  });

  test("with the keyboard open the figure uses the band up to just under the top", () => {
    const range = sizeRange("phone", keyboard);
    // feet line 394, top limit 8, 20px headroom: up to 366px tall, capped by width.
    expect(range.maxHeight).toBe(292);
    expect(fittedFigure(figureForLevel(1, range), "phone", keyboard).room).toBe(true);
  });

  const tablet: LayoutContext = { ...desktop, viewport: { width: 960, height: 800 } };

  test("tablet: shrinks to the free gutter, never below a readable size", () => {
    const roomy: LayoutContext = { ...tablet, column: { left: 305, top: 80, width: 700, height: 600 } };
    const chosen = figureForLevel(1, sizeRange("tablet", roomy));
    const fitted = fittedFigure(chosen, "tablet", roomy);
    expect(fitted.room).toBe(true);
    expect(fitted.figure.width).toBeLessThan(chosen.width);
    expect(fitted.figure.width).toBeGreaterThanOrEqual(READABLE_FIGURE.width);
  });

  test("tablet with no gutter at all: step aside at a readable size", () => {
    const chosen = figureForLevel(0.5, sizeRange("tablet", tablet));
    const fitted = fittedFigure(chosen, "tablet", tablet);
    expect(fitted.room).toBe(false);
    expect(fitted.figure).toEqual(READABLE_FIGURE);
  });

  test("no gutter never enlarges a figure already smaller than readable", () => {
    const small = { width: 80, height: 120 };
    expect(fittedFigure(small, "tablet", tablet).figure).toEqual(small);
  });
});

describe("desktop size stability", () => {
  // Measured layouts: the conversation rail and the inspector open and close,
  // the composer grows, and the reading column is as wide as the panel.
  const viewport = { width: 1440, height: 900 };
  const layouts: Record<string, LayoutContext> = {
    railClosed: {
      viewport,
      panel: { left: 242, top: 54, width: 1174, height: 834 },
      composer: { left: 242, top: 768, width: 1174, height: 120 },
      column: { left: 393, top: 54, width: 872, height: 700 },
      content: { left: 242, top: 54, width: 1174, height: 834 },
    },
    railOpen: {
      viewport,
      panel: { left: 490, top: 54, width: 926, height: 834 },
      composer: { left: 490, top: 768, width: 926, height: 120 },
      column: { left: 517, top: 54, width: 872, height: 700 },
      content: { left: 490, top: 54, width: 926, height: 834 },
    },
    inspectorOpen: {
      viewport,
      panel: { left: 490, top: 54, width: 520, height: 834 },
      composer: { left: 490, top: 700, width: 520, height: 188 },
      column: { left: 501, top: 54, width: 498, height: 640 },
      content: { left: 490, top: 54, width: 520, height: 834 },
    },
    composerGrown: {
      viewport,
      panel: { left: 490, top: 54, width: 926, height: 834 },
      composer: { left: 490, top: 600, width: 926, height: 288 },
      column: { left: 517, top: 54, width: 872, height: 540 },
      content: { left: 490, top: 54, width: 926, height: 834 },
    },
  };

  const drawn = (level: number, context: LayoutContext) =>
    fittedFigure(figureForLevel(level, sizeRange("desktop", context)), "desktop", context);

  test("panels, composer and column never change the drawn size", () => {
    for (const level of [0, 0.25, 0.5, 0.75, 1]) {
      const sizes = Object.values(layouts).map((context) => drawn(level, context));
      for (const size of sizes) {
        expect(size).toEqual(sizes[0]!);
        expect(size.room).toBe(true);
      }
    }
  });

  test("the chosen level maps to a fixed height", () => {
    expect(drawn(0, layouts.railOpen!).figure).toEqual({ width: 148, height: 222 });
    expect(drawn(1, layouts.railOpen!).figure).toEqual({ width: 288, height: DESKTOP_FULL_HEIGHT });
  });

  test("never smaller than Compact, even when the gutter is gone", () => {
    for (const context of Object.values(layouts)) {
      expect(drawn(0, context).figure.height).toBe(DESKTOP_STABLE_RANGE.minHeight);
    }
  });

  test("a small window-height change does not resize a figure that fits", () => {
    const base = layouts.railOpen!;
    const nudged = { ...base, viewport: { width: 1403, height: 877 } };
    expect(drawn(1, nudged).figure).toEqual(drawn(1, base).figure);
  });

  test("a short window caps the drawn size by height only, down to Compact", () => {
    const short = { ...layouts.railOpen!, viewport: { width: 1024, height: 576 } };
    expect(desktopHeightCap(short)).toBe(576 - 64 - 20 - 250 - 10);
    expect(drawn(1, short).figure.height).toBe(desktopHeightCap(short));
    const tiny = { ...short, viewport: { width: 1024, height: 360 } };
    expect(desktopHeightCap(tiny)).toBe(222);
    expect(drawn(1, tiny).figure.height).toBe(222);
  });

  test("resizing starts from the drawn size when the window caps it", () => {
    const short = { ...layouts.railOpen!, viewport: { width: 1024, height: 576 } };
    const range = sizeRange("desktop", short);
    const fitted = drawn(1, short);
    const shown = visibleLevel(1, fitted.figure, range);
    expect(shown.capped).toBe(true);
    expect(heightForLevel(shown.level, range)).toBeCloseTo(fitted.figure.height, 0);
    expect(visibleLevel(0.5, drawn(0.5, layouts.railOpen!).figure, range)).toEqual({
      level: 0.5,
      capped: false,
    });
  });
});
