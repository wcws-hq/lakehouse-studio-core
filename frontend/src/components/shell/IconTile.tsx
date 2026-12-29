// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import type { CSSProperties, ReactNode } from "react";
import { cx } from "./cx";

/** The six accent hues of the design system. Blue is the primary accent. */
export type Hue = "blue" | "violet" | "cyan" | "emerald" | "amber" | "rose";

const TOKEN: Record<Hue, string> = { blue: "accent", violet: "accent-2", cyan: "accent-3", emerald: "accent-4", amber: "accent-5", rose: "accent-6" };

export const HUES = Object.keys(TOKEN) as Hue[];

/** CSS color of a hue (text and icons). */
export function hueColor(h: Hue): string { return `var(--${TOKEN[h]})`; }
/** Soft tinted surface of a hue. */
export function hueBg(h: Hue): string { return `var(--${TOKEN[h]}-bg)`; }
/** Tinted border of a hue. */
export function hueLine(h: Hue): string { return `var(--${TOKEN[h]}-line)`; }

const SIZE = {
  xs: "size-5 rounded-[5px] [&_svg]:size-3!",
  sm: "size-6 rounded-md [&_svg]:size-3.5!",
  md: "size-8 rounded-lg [&_svg]:size-4!",
  lg: "size-10 rounded-[10px] [&_svg]:size-5!",
} as const;

/** Icon on a tinted square in one of the accent hues. `glow` adds a soft halo (selected or hero states). */
export function IconTile({ icon, hue = "blue", size = "md", glow, className }: { icon: ReactNode; hue?: Hue; size?: keyof typeof SIZE; glow?: boolean; className?: string }) {
  const style: CSSProperties = {
    color: hueColor(hue),
    background: hueBg(hue),
    boxShadow: `inset 0 0 0 1px ${hueLine(hue)}${glow ? `, 0 0 20px -6px ${hueColor(hue)}` : ""}`,
  };
  return <span aria-hidden className={cx("inline-flex shrink-0 items-center justify-center", SIZE[size], className)} style={style}>{icon}</span>;
}
