// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

type ReplicationSettings = { publishing: boolean; max_wal_senders: number; max_replication_slots: number; max_slot_wal_keep_gb: number };

/** GET /api/lakebase/{instance}/replication (and the same fields in the answer of the settings and restart calls). */
export type ReplicationStatus = {
  available: boolean;
  detail: string;
  settings: ReplicationSettings;
  bounds: Record<"max_wal_senders" | "max_replication_slots" | "max_slot_wal_keep_gb", { min: number; max: number }>;
  reach: { scope: string; external_subscribers: boolean; host: string; port: number; detail: string };
  database?: string;
  wal_level: string | null;
  ready_to_publish?: boolean;
  restart_required: boolean;
  pending?: string[];
  running?: Record<string, string>;
  logical_slots?: number;
  server_version?: number;
  schema_publications?: boolean;
  role?: { name: string; exists: boolean; replication: boolean };
};

export type Publication = {
  name: string;
  owner: string;
  all_tables: boolean;
  insert: boolean;
  update: boolean;
  delete: boolean;
  truncate: boolean;
  via_root: boolean;
  schemas: string[];
  table_count: number;
  sample: string[];
};
export type PublicationList = { database: string; items: Publication[]; truncated: boolean };

type PublishTable = { schema: string; name: string; partitioned: boolean; replica_identity: string; primary_key: boolean; publications: string[] };
export type PublishTables = { database: string; tables: PublishTable[]; truncated: boolean };

export type PublicationResult = { name: string; created: boolean; warnings: string[] };

export type Slot = {
  name: string;
  plugin: string | null;
  type: string;
  database: string | null;
  active: boolean;
  active_pid: number | null;
  temporary: boolean;
  wal_status: string | null;
  lag_bytes: number | null;
  safe_wal_size: number | null;
};
export type SlotList = { items: Slot[]; truncated: boolean };

export type Connection = { database: string; host: string; port: number; role: string; sslmode: string; sql: string };
export type RoleIssued = { role: string; password: string; created: boolean };

export type SubscriptionState = "streaming" | "copying" | "starting" | "stopped" | "disabled" | "detached";

export type Subscription = {
  name: string;
  owner: string;
  enabled: boolean;
  slot_name: string | null;
  publications: string[];
  detached: boolean;
  detached_slot: string | null;
  source: { host: string | null; port: number | null; database: string | null; user: string | null; sslmode: string | null };
  passfile: boolean;
  password_in_catalog: boolean;
  tables: { total: number; ready: number; states: Record<string, number>; not_ready: { schema: string; name: string; state: string; label: string }[] };
  worker: { running: boolean; received_lsn: string | null; latest_end_lsn: string | null; message_age_seconds: number | null };
  errors: number | null;
  state: SubscriptionState;
};
export type SubscriptionList = { database: string; items: Subscription[]; truncated: boolean };

export type SourceCheck = {
  reachable: boolean;
  server_version: string;
  wal_level: string;
  can_replicate: boolean;
  slots_free: number;
  publications: { name: string; all_tables: boolean; table_count: number }[];
  table_count: number;
  missing_locally: string[];
  problems: string[];
  warnings: string[];
  ok: boolean;
};

export type Cutover = {
  name: string;
  ready: boolean;
  checks: { id: "enabled" | "worker" | "tables" | "lag"; ok: boolean; detail: string }[];
  lag: { known: boolean; bytes?: number; slot_active?: boolean; detail: string };
  tables: { total: number; ready: number; truncated: boolean };
  sequences: string[];
  sequences_truncated: boolean;
  steps: string[];
};

export type SourceForm = { host: string; port: string; database: string; user: string; password: string; sslmode: "disable" | "prefer" | "require" | "verify-ca" | "verify-full" };
