// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

/** Shapes returned by `/api/account/usage/*`. Every figure that could not be derived from stored data is null. */
export type UsageDay = {
  date: string; slug: string; queries: number | null; failed_queries: number | null; compute_hours: number | null;
  warehouse_hours: number | null; serverless_hours: number | null; job_runs: number | null; job_hours: number | null; estimated_cost: number | null;
};

export type UsageItem = {
  slug: string; name: string; color: string | null; status: string;
  queries: number | null; failed_queries: number | null; users: number | null;
  job_runs: number | null; failed_job_runs: number | null; job_hours: number | null;
  warehouse_hours: number | null; serverless_hours: number | null; compute_hours: number | null; dbu_hours: number | null;
  warehouse_cost: number | null; cloud_cost: number | null; estimated_cost: number | null;
  queries_30d: number | null; compute_hours_30d: number | null;
  unavailable: string[]; notes: string[];
};

type UsageWarehouse = { id: string; name: string; size: string; type: string; state: string; hours: number; dbu_hours: number; estimated_cost: number };
type UsagePool = { id: string; name: string; provider: string; hours: number; estimated_cost: number; workers: number };
export type UsageDetail = UsageItem & { days: number; daily: UsageDay[]; warehouses: UsageWarehouse[]; pools: UsagePool[] };

export type CloudRow = { slug: string; name: string; provider: string; pools: number; hours: number; estimated_cost: number };

export type UsageSummary = {
  days: number; generated_at: string;
  rates: { dbu_usd: number; note: string };
  /** Warehouse uptime older than this many days is not recorded. */
  warehouse_history_days: number;
  totals: {
    queries: number | null; failed_queries: number | null; compute_hours: number | null; estimated_cost: number | null; job_runs: number | null;
    workspaces: number; active_workspaces: number; incomplete: string[];
  };
  items: UsageItem[]; daily: UsageDay[]; cloud: CloudRow[];
};

export const PERIODS = [7, 30, 90];
export const NOT_RECORDED = "not recorded";

export function fmtCount(v: number | null | undefined): string {
  return v === null || v === undefined ? NOT_RECORDED : v.toLocaleString();
}

export function fmtHours(v: number | null | undefined): string {
  if (v === null || v === undefined) return NOT_RECORDED;
  if (v > 0 && v < 0.01) return "under 0.01 h";
  return `${v.toLocaleString(undefined, { maximumFractionDigits: 2 })} h`;
}

export function fmtCost(v: number | null | undefined): string {
  if (v === null || v === undefined) return NOT_RECORDED;
  if (v > 0 && v < 0.01) return "under $0.01";
  return `$${v.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
}

export const PROVIDER_LABELS: Record<string, string> = {
  local: "Local worker", host: "SSH host", aws: "AWS", gcp: "Google Cloud", azure: "Azure", digitalocean: "DigitalOcean",
};
