// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

/** Most words a cloud draws; the table view keeps all of them. */
export const MAX_WORDS = 150;

export type WordBox = { x: number; y: number; size: number };
/** One entry per word, null for a word that did not fit. */
export type WordLayout = (WordBox | null)[];
export type Measure = (text: string, size: number) => number;

type Rect = { x0: number; y0: number; x1: number; y1: number };

const PAD = 3;
const MIN_PX = 10;
/** Each retry draws everything smaller, until the last one which keeps whatever fits. */
const SCALES = [1, 0.9, 0.8, 0.71, 0.63, 0.56, 0.5, 0.44, 0.39, 0.34];

/** Font size by value: the area of a word follows its value, so the size follows the square root. */
function sizesFor(values: number[], maxPx: number, minPx: number): number[] {
  let lo = Infinity;
  let hi = -Infinity;
  for (const v of values) {
    if (v < lo) lo = v;
    if (v > hi) hi = v;
  }
  return values.map((v) => (hi > lo ? minPx + Math.sqrt((v - lo) / (hi - lo)) * (maxPx - minPx) : (minPx + maxPx) / 2));
}

/**
 * Walks an Archimedean spiral from the center until the word fits inside the box without touching a placed word.
 * Deterministic: the same words and size always give the same picture.
 */
function spiral(w: number, h: number, W: number, H: number, rects: Rect[]): { x: number; y: number } | null {
  const ax = Math.min(3, Math.max(0.5, W / H));
  const pitch = Math.max(h * 0.45, 4);
  const limit = Math.hypot(W, H);
  for (let theta = 0; ; ) {
    const r = (pitch * theta) / (2 * Math.PI);
    if (r * Math.max(ax, 1) > limit) return null;
    const x = W / 2 + r * Math.cos(theta) * ax;
    const y = H / 2 + r * Math.sin(theta);
    const x0 = x - w / 2;
    const y0 = y - h / 2;
    const x1 = x + w / 2;
    const y1 = y + h / 2;
    if (x0 >= 0 && y0 >= 0 && x1 <= W && y1 <= H && !rects.some((q) => x0 < q.x1 && x1 > q.x0 && y0 < q.y1 && y1 > q.y0)) return { x, y };
    theta += Math.max(0.04, Math.min(0.5, 7 / Math.max(r, 7)));
  }
}

function attempt(texts: string[], sizes: number[], W: number, H: number, measure: Measure, strict: boolean): { layout: WordLayout; placed: number } {
  const rects: Rect[] = [];
  const layout: WordLayout = [];
  let placed = 0;
  for (let i = 0; i < texts.length; i++) {
    const w = measure(texts[i], sizes[i]) + PAD * 2;
    const h = sizes[i] * 1.12 + PAD * 2;
    const at = spiral(w, h, W, H, rects);
    if (!at) {
      if (strict) return { layout, placed: -1 };
      layout.push(null);
      continue;
    }
    rects.push({ x0: at.x - w / 2, y0: at.y - h / 2, x1: at.x + w / 2, y1: at.y + h / 2 });
    layout.push({ x: at.x, y: at.y, size: sizes[i] });
    placed++;
  }
  return { layout, placed };
}

/** Places words (largest value first) in a W by H box. Sizes shrink step by step until every word fits; the last pass keeps what fits and drops the rest. */
export function layoutWords(texts: string[], values: number[], W: number, H: number, measure: Measure): WordLayout {
  if (texts.length === 0 || W < 20 || H < 20) return texts.map(() => null);
  const maxPx = Math.min(80, Math.max(20, Math.sqrt(W * H) / 5));
  const clean = values.map((v) => Math.max(0, v));
  const sizesAt = (scale: number) => {
    const top = Math.max(maxPx * scale, MIN_PX);
    return sizesFor(clean, top, Math.min(Math.max(MIN_PX, top * 0.18), top));
  };
  for (const scale of SCALES.slice(0, -1)) {
    const { layout, placed } = attempt(texts, sizesAt(scale), W, H, measure, true);
    if (placed >= 0) return layout;
  }
  return attempt(texts, sizesAt(SCALES[SCALES.length - 1]), W, H, measure, false).layout;
}
