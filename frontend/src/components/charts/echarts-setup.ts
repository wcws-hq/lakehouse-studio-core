// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import * as echarts from "echarts/core";
import { BarChart, BoxplotChart, CustomChart, FunnelChart, HeatmapChart, LineChart, MapChart, ParallelChart, PieChart, SankeyChart, ScatterChart, SunburstChart, TreemapChart } from "echarts/charts";
import {
  AriaComponent,
  AxisPointerComponent,
  DataZoomComponent,
  GeoComponent,
  GridComponent,
  LegendComponent,
  MarkLineComponent,
  ParallelComponent,
  TimelineComponent,
  TooltipComponent,
  TransformComponent,
  VisualMapComponent,
} from "echarts/components";
import { CanvasRenderer, SVGRenderer } from "echarts/renderers";
import { LabelLayout, LegacyGridContainLabel, UniversalTransition } from "echarts/features";

/** The only ECharts modules the app ships. Loaded lazily by Chart so server rendering never touches the library. */
echarts.use([
  BarChart,
  BoxplotChart,
  CustomChart,
  FunnelChart,
  HeatmapChart,
  LineChart,
  MapChart,
  ParallelChart,
  PieChart,
  SankeyChart,
  ScatterChart,
  SunburstChart,
  TreemapChart,
  AriaComponent,
  AxisPointerComponent,
  DataZoomComponent,
  GeoComponent,
  GridComponent,
  LegendComponent,
  MarkLineComponent,
  ParallelComponent,
  TimelineComponent,
  TooltipComponent,
  TransformComponent,
  VisualMapComponent,
  CanvasRenderer,
  SVGRenderer,
  LabelLayout,
  LegacyGridContainLabel,
  UniversalTransition,
]);

export { echarts };
