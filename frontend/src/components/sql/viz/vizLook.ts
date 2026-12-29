// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { ChartArea, ChartCandlestick, ChartColumn, ChartLine, ChartNoAxesColumn, ChartNoAxesCombined, ChartPie, ChartScatter, Cloud, Funnel, Grid2x2, Grid3x3, Hash, Map as MapIcon, Sun, Table2, Workflow, type LucideIcon } from "lucide-react";
import type { Hue } from "@/components/shell";
import type { VizType } from "../types";

/** Icon and accent hue of each visualization type, shared by the editor's type picker and the result tabs. */
export const VIZ_LOOK: Record<VizType, { icon: LucideIcon; hue: Hue }> = {
  bar: { icon: ChartColumn, hue: "blue" },
  line: { icon: ChartLine, hue: "cyan" },
  area: { icon: ChartArea, hue: "emerald" },
  pie: { icon: ChartPie, hue: "amber" },
  scatter: { icon: ChartScatter, hue: "violet" },
  bubble: { icon: ChartScatter, hue: "rose" },
  histogram: { icon: ChartNoAxesColumn, hue: "blue" },
  heatmap: { icon: Grid3x3, hue: "rose" },
  counter: { icon: Hash, hue: "violet" },
  box: { icon: ChartCandlestick, hue: "cyan" },
  cohort: { icon: Grid2x2, hue: "emerald" },
  combo: { icon: ChartNoAxesCombined, hue: "blue" },
  funnel: { icon: Funnel, hue: "amber" },
  map: { icon: MapIcon, hue: "emerald" },
  pivot: { icon: Table2, hue: "violet" },
  sankey: { icon: Workflow, hue: "cyan" },
  sunburst: { icon: Sun, hue: "amber" },
  wordcloud: { icon: Cloud, hue: "rose" },
};
