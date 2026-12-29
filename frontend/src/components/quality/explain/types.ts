// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import type { ParamMap } from "@/components/sql/types";

type PlanScan = { table: string; filters: string[]; columns: string[] | null; rows_scanned?: number | null };

export type PlanNode = {
  id: string;
  name: string;
  detail: string;
  est_rows: number | null;
  actual_rows: number | null;
  time_ms: number | null;
  percent_of_total: number | null;
  bytes: number | null;
  spill: boolean;
  scan: PlanScan | null;
  children: PlanNode[];
  extra: Record<string, unknown>;
};

export type Advice = { code: string; severity: "info" | "warn" | "high"; title: string; detail: string; node_id: string | null };

export type ExplainResult = {
  engine: string;
  analyze: boolean;
  /** A row filter or column mask applies to the caller, so the plan shows the rewritten query. */
  governed: boolean;
  plan: { root: PlanNode };
  text: string;
  advice: Advice[];
  total_ms: number | null;
  warnings: string[];
};

/** What the dialog sends: the statement as the editor would run it (parameters bound by the server). */
export type ExplainTarget = {
  statement: string;
  engine: string;
  schema: string | null;
  params?: ParamMap;
};
