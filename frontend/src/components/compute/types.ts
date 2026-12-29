// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

type WarehouseState = "Stopped" | "Starting" | "Running" | "Stopping";

export type Warehouse = {
  id: string;
  name: string;
  engine: string;
  type: "Serverless" | "Pro" | "Classic";
  size: string;
  min_clusters: number;
  max_clusters: number;
  auto_stop_minutes: number;
  state: WarehouseState;
  last_error: string | null;
  created_by: string;
  created_at: string;
  updated_at: string;
  last_active_at: string | null;
  started_at: string | null;
  active_queries: number;
  queued_queries: number;
  max_queries: number;
  active_clusters: number;
  peak_queries: number;
  dbu: number;
  /** The strongest access level the signed-in person holds on this warehouse; decides which buttons the pages show. */
  my_level: "CAN_VIEW" | "CAN_USE" | "CAN_MONITOR" | "CAN_MANAGE" | null;
};

export type WarehouseDetail = Warehouse & { stats: { total: number; failed: number; avg_duration_ms: number } };

export type WarehouseQuery = {
  id: number;
  statement: string;
  status: "Finished" | "Failed";
  started_at: string;
  duration_ms: number | null;
  row_count: number | null;
  error: string | null;
  user: string;
};

export type WarehouseMeta = {
  sizes: { name: string; dbu: number }[];
  types: Warehouse["type"][];
  engines: string[];
  default_engine: string;
  queries_per_cluster: number;
  max_clusters: number;
  defaults: { size: string; auto_stop_minutes: number };
};

export type ConfigField = { key: string; label: string; type: "string" | "int" | "bool" | "password"; help?: string };

export type EngineInfo = {
  name: string;
  kind: string;
  label: string;
  description: string;
  status: "ready" | "stopped" | "unreachable" | "unavailable";
  detail: string;
  version: string | null;
  latency_ms: number | null;
  can_lifecycle: boolean;
  fields: ConfigField[];
  config: Record<string, string | number | boolean>;
  is_default: boolean;
  warehouses: number;
  dbt_profile: string;
};

export type EngineList = { default: string; engines: EngineInfo[] };

export type ResourceEvent = {
  id: number;
  ts: string;
  actor: string;
  action: string;
  outcome: string;
  details: Record<string, unknown> | null;
};

/** One row of /api/compute/resources: an engine (addressed by engine name) or an SSH host (addressed by connection id). */
export type ComputeResource = {
  id: string;
  kind: "engine" | "host";
  name: string;
  engine: string | null;
  type: string;
  status: EngineInfo["status"] | "unknown";
  detail: string;
  version: string | null;
  warehouses: number;
  creator: string;
  can_lifecycle: boolean;
  can_configure: boolean;
  host_id: string | null;
  address?: string;
  components?: string[];
};

