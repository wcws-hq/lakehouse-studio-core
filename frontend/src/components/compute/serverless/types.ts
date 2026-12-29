// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

export type PoolKind = "local" | "aws" | "gcp" | "azure" | "digitalocean" | "host";
type PoolState = "UP" | "INIT" | "SCALED_TO_ZERO";
export type ClusterState = "INIT" | "UP" | "STOPPED" | "DOWN" | "FAILED";
export type RunStatus = "queued" | "starting" | "running" | "success" | "failed" | "cancelled" | "refused";
export type RunKind = "sql" | "shell" | "python" | "dbt";

export type KindInfo = { kind: PoolKind; label: string; needs_connection: boolean; provider?: string; note: string };
export type ConnectionRef = { id: string; name: string; status: string };

export type Config = {
  region: string | null;
  cpus: string | null;
  memory: string | null;
  accelerators: string | null;
  instance_type: string | null;
  disk_gb: number;
  image: string | null;
  spot: boolean;
  idle_minutes: number;
  idle_action: "stop" | "down";
  max_workers: number;
  setup: string;
  packages: string[];
  max_daily_spend: number | null;
  hourly_cost: number | null;
  python: string | null;
};

export type Meta = {
  skypilot: { installed: boolean; version: string | null };
  kinds: KindInfo[];
  unsupported: { provider: string; label: string; reason: string }[];
  connections: Record<string, ConnectionRef[]>;
  defaults: Config;
};

export type Pool = {
  id: string;
  name: string;
  kind: PoolKind;
  connection_id: string | null;
  connection_name: string | null;
  connection_missing: boolean;
  config: Config;
  created_by: string;
  created_at: string;
  updated_at: string;
  clusters: number;
  up: number;
  state: PoolState;
  queued: number;
  spent_today: number;
  daily_limit: number | null;
  guard_blocking: boolean;
  engine: string;
};

type Budget = { limit: number | null; spent_today: number; remaining: number | null };

export type Cluster = {
  id: string;
  pool_id: string;
  name: string;
  state: ClusterState;
  detail: string | null;
  hourly_cost: number;
  instance: string | null;
  created_at: string | null;
  started_at: string | null;
  stopped_at: string | null;
  last_activity_at: string | null;
  busy: string | null;
  active_runs: number;
  spent: number;
  meta: { pid?: number; image?: string; dir?: string; sky_cluster?: string; infra?: string };
};

export type PoolDetail = Pool & { active_runs: number; cluster_list: Cluster[]; budget: Budget };

export type Estimate = { hourly_cost: number; instance: string; note: string | null; budget: Budget };
export type TaskYaml = { provision: string; run: string; infra: string };
export type CheckResult = { enabled: boolean; reason: string | null };
export type PlanResult = { ok: boolean; exit_code: number; output: string; task_yaml: string };

export type Run = {
  id: number;
  pool_id: string;
  cluster_id: string | null;
  kind: RunKind;
  label: string | null;
  status: RunStatus;
  cold_start: boolean;
  queued_at: string | null;
  started_at: string | null;
  ended_at: string | null;
  error: string | null;
  job_run_id: number | null;
  task_key: string | null;
  actor: string | null;
  artifacts: { name: string; size: number }[];
  remote_id: string | null;
};

export type RunLog = { run: Run; log: string; next_offset: number };

export type PoolEvent = { id: number; ts: string; pool_id: string; cluster_id: string | null; kind: string; message: string; details: unknown };

export const ACTIVE_RUN: RunStatus[] = ["queued", "starting", "running"];
