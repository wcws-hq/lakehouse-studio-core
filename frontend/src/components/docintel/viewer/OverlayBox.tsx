// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { memo } from "react";
import { cx } from "../ui";
import type { Overlay } from "./model";

type OverlayBoxProps = {
  overlay: Overlay;
  z: number;
  selected: boolean;
  hovered: boolean;
  /** Reachable with Tab. The other boxes are reached through the Structure and Tables tabs and the field keys. */
  tabbable: boolean;
  showChip: boolean;
  onSelect: (o: Overlay) => void;
  onHover: (o: Overlay | null, x: number, y: number, follow: boolean) => void;
};

/** The page image is white paper in every theme, so a mark takes the paper variant of its theme color (`var(--ok)` becomes `var(--paper-ok)`, see globals.css). */
const onPaper = (color: string): string => color.replace("var(--", "var(--paper-");

/**
 * One region over the page image. Position and size are percentages of the page box (the bbox is 0..1 of the same image), so the box stays on its
 * region at every zoom. The border and tint carry the layer color, the field name chip carries the confidence color.
 */
export const OverlayBox = memo(function OverlayBox({ overlay: o, z, selected, hovered, tabbable, showChip, onSelect, onHover }: OverlayBoxProps) {
  const { x0, y0, x1, y1 } = o.bbox;
  const isField = o.layer === "fields";
  const fill = selected ? 26 : hovered ? 18 : isField ? 11 : 7;
  const color = onPaper(o.color);
  return (
    <button type="button" data-overlay data-overlay-id={o.id} aria-label={o.name} aria-pressed={selected} tabIndex={tabbable ? 0 : -1}
      onClick={(e) => { e.stopPropagation(); onSelect(o); }}
      onPointerEnter={(e) => onHover(o, e.clientX, e.clientY, true)} onPointerLeave={() => onHover(null, 0, 0, false)}
      onFocus={(e) => { const r = e.currentTarget.getBoundingClientRect(); onHover(o, r.left, r.bottom, false); }} onBlur={() => onHover(null, 0, 0, false)}
      className={cx("absolute box-border cursor-pointer rounded-[2px] p-0 outline-offset-2 focus-visible:outline-2 focus-visible:outline-[var(--paper-ink)]", isField || selected ? "border-2" : "border")}
      style={{
        left: `${x0 * 100}%`, top: `${y0 * 100}%`, width: `${(x1 - x0) * 100}%`, height: `${(y1 - y0) * 100}%`, minWidth: 8, minHeight: 8, zIndex: z,
        borderColor: color, borderStyle: o.cell != null ? "dashed" : "solid", background: `color-mix(in srgb, ${color} ${fill}%, transparent)`,
        boxShadow: selected ? `0 0 0 3px color-mix(in srgb, ${color} 40%, transparent)` : undefined,
      }}>
      {o.chip && (showChip || selected || hovered) && (
        <span aria-hidden className={cx("pointer-events-none absolute left-[-2px] max-w-[220px] truncate rounded-sm px-1 text-[11px] font-medium leading-4", y0 < 0.035 ? "top-full mt-px" : "bottom-full mb-px")}
          style={{ background: color, color: "var(--paper-fg)" }}>
          {o.chip}
        </span>
      )}
    </button>
  );
});
