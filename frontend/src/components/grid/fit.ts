// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { MAX_COL } from "./layout";

/** Horizontal room a header needs beyond its text: type glyph, sort arrow, menu button and padding. */
const HEADER_EXTRA = 84;
const CELL_EXTRA = 24;
const FIT_MAX = 600;
const FIT_MIN = 72;

let ctx: CanvasRenderingContext2D | null | undefined;
let family = "";

function measurer(weight: number): ((text: string) => number) {
  if (ctx === undefined) {
    ctx = typeof document === "undefined" ? null : document.createElement("canvas").getContext("2d");
    family = typeof document === "undefined" ? "" : getComputedStyle(document.body).fontFamily;
  }
  const c = ctx;
  if (!c) return (text) => text.length * 7.4;
  c.font = `${weight} 13px ${family}`;
  return (text) => c.measureText(text).width;
}

/**
 * Column width that fits the header and the widest of the sample texts, within sane bounds.
 * `texts` are what the cells display, so numbers are measured with their separators.
 */
export function fitWidth(header: string, texts: readonly string[], opts: { min?: number; max?: number } = {}): number {
  const head = measurer(600);
  let w = head(header) + HEADER_EXTRA;
  const body = measurer(400);
  for (const t of texts) w = Math.max(w, body(t.length > 80 ? t.slice(0, 80) : t) + CELL_EXTRA);
  return Math.round(Math.min(opts.max ?? FIT_MAX, MAX_COL, Math.max(opts.min ?? FIT_MIN, w)));
}
