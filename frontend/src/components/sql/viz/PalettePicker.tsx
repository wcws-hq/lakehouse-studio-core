// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useMemo } from "react";
import { Select, type SelectOption } from "@/components/shell";
import { VIZ_PALETTE_CHOICES, useChartPalette } from "@/components/charts";

function Swatches({ colors }: { colors: readonly string[] }) {
  return <span className="flex shrink-0 gap-0.5">{colors.slice(0, 8).map((c, i) => <span key={i} className="size-3 rounded-[3px] shadow-[inset_0_0_0_1px_var(--line)]" style={{ background: c }} />)}</span>;
}

/** Per-visualization palette: "default" follows the theme (or the notebook default), the others are the named palettes of the chart engine. */
export function PalettePicker({ value, onChange, defaultLabel = "Default (follow theme)", "aria-label": aria = "Color palette" }: {
  value: string | undefined; onChange: (id: string) => void; defaultLabel?: string; "aria-label"?: string;
}) {
  const themeColors = useChartPalette();
  const options = useMemo<SelectOption[]>(() => [
    { value: "default", label: <span className="flex items-center gap-3"><span className="min-w-0 flex-1 truncate">{defaultLabel}</span><Swatches colors={themeColors} /></span> },
    ...VIZ_PALETTE_CHOICES.map((p) => ({ value: p.id, label: <span className="flex items-center gap-3"><span className="min-w-0 flex-1 truncate">{p.label}</span><Swatches colors={p.colors} /></span> })),
  ], [themeColors, defaultLabel]);
  const known = value && VIZ_PALETTE_CHOICES.some((p) => p.id === value) ? value : "default";
  return <Select value={known} onChange={onChange} options={options} className="w-full" aria-label={aria} />;
}
