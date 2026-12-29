// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * How much of a very large result each visualization draws. Rows are always aggregated before a spec is built;
 * these caps keep the picture readable and fast, and the chart says so when it applies one.
 */
export const LIMITS = {
  /** Groups on a box plot's X axis. */
  boxGroups: 40,
  /** Values on the X axis of a combo chart. */
  categories: 500,
  funnelStages: 30,
  sankeyLinks: 200,
  /** Largest children kept per level of a sunburst, center out. The rest of a level is grouped as "Other". */
  sunburstChildren: [12, 8, 6],
  words: 150,
  mapPoints: 5000,
  mapRegions: 500,
  cohorts: 60,
  stages: 60,
  pivotRows: 500,
  pivotCols: 40,
} as const;
