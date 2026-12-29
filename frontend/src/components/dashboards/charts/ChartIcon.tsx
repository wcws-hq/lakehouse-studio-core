// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { ChartArea, ChartCandlestick, ChartColumn, ChartLine, ChartNoAxesColumn, ChartNoAxesCombined, ChartPie, ChartScatter, Cloud, Funnel, Grid2x2, Grid3x3, Hash, LayoutGrid, Map as MapIcon, Table, TableProperties, Target, Waypoints, type LucideIcon } from "lucide-react";
import type { ChartType } from "../types";

const ICONS: Record<ChartType, LucideIcon> = {
  bar: ChartColumn,
  line: ChartLine,
  area: ChartArea,
  combo: ChartNoAxesCombined,
  scatter: ChartScatter,
  pie: ChartPie,
  heatmap: Grid3x3,
  histogram: ChartNoAxesColumn,
  funnel: Funnel,
  box: ChartCandlestick,
  treemap: LayoutGrid,
  sankey: Waypoints,
  cohort: Grid2x2,
  sunburst: Target,
  wordcloud: Cloud,
  map: MapIcon,
  counter: Hash,
  table: Table,
  pivot: TableProperties,
};

export function ChartIcon({ chart, size = 16 }: { chart: ChartType; size?: number }) {
  const Icon = ICONS[chart];
  return <Icon size={size} aria-hidden />;
}
