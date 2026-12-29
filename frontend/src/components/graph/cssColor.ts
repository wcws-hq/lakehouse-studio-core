// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

/** Resolves a CSS variable such as `--accent` (or a `var(--accent)` string) to the color the browser computed, for places that cannot take var(): the minimap and the PNG export. */
export function cssColor(v: string): string {
  if (typeof document === "undefined") return "#888";
  const name = v.startsWith("var(") ? v.slice(4, -1) : v;
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim() || "#888";
}
