// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

export type EnvColor = "red" | "amber" | "green" | "blue" | "accent" | "gray";
export type EnvStatus = "running" | "starting" | "stopped" | "error";

/** An environment as served by the control plane (`/api/environments`). */
export type Env = {
  slug: string;
  name: string;
  description: string;
  color: EnvColor;
  protected: boolean;
  read_only: boolean;
  require_confirm: boolean;
  deploy_freeze: boolean;
  settings_editors: string[];
  run_schedulers: boolean;
  idle_stop_minutes: number;
  /** The port, process and error text of the instance (`port_offset`, `instance_port`, `pid`, `last_error`) go only to account admins and the admins of the workspace. */
  port_offset?: number;
  instance_port?: number;
  dbt_target: string;
  dbt_schema_suffix: string;
  default_engine: string | null;
  default_warehouse: string | null;
  readonly_allow: string[];
  is_default: boolean;
  created_at: string;
  status: EnvStatus;
  pid?: number | null;
  started_at: number | null;
  last_error?: string | null;
  /** Suspended by an account admin: it does not start and refuses requests until resumed (account console). */
  suspended: boolean;
};

export type EnvList = { items: Env[]; current: string; managed: boolean };

/** The environment this API instance serves, as seen by the signed-in caller (`/api/environment/current`). */
export type CurrentInfo =
  | { managed: false }
  | {
      managed: true;
      slug: string;
      name: string;
      color: EnvColor;
      protected: boolean;
      read_only: boolean;
      require_confirm: boolean;
      deploy_freeze: boolean;
      dbt_target: string;
      dbt_schema_suffix: string;
      default_engine: string | null;
      default_warehouse: string | null;
      can_edit_settings: boolean;
      permissions: string[];
    };

export type KindInfo = { id: string; label: string; description: string };

export type AuditEntry = { id: string; ts: string; actor: string; action: string; env: string; details: unknown; outcome: string };

export type Mapping = {
  engine?: Record<string, string>;
  warehouse?: Record<string, string>;
  catalog?: Record<string, string>;
  schema?: Record<string, string>;
  text?: { find: string; replace: string }[];
};

export type PromotionItemStatus = "new" | "changed" | "unchanged";
export type PreviewItem = {
  kind: string;
  name: string;
  status: PromotionItemStatus;
  source_hash: string;
  target_hash: string | null;
  before: unknown;
  after: unknown;
};
export type TargetRules = { protected: boolean; read_only: boolean; deploy_freeze: boolean; require_confirm: boolean; blocked_reason: string | null };
export type PreviewExcluded = { kind: string; name: string; reason: string };
export type PreviewResponse = { items: PreviewItem[]; counts: Record<PromotionItemStatus, number>; excluded: PreviewExcluded[]; target_rules: TargetRules };

export type ResultStatus = "created" | "updated" | "unchanged" | "failed";
type PromotionResult = { kind: string; name: string; status: ResultStatus; error: string | null };
export type PromotionStatus = "applied" | "dry_run" | "partial" | "failed";
export type ApplyResponse = { id: string; status: PromotionStatus; results: PromotionResult[]; counts: Record<string, number>; rollback_available: boolean };
export type HistoryEntry = {
  id: string;
  ts: string;
  actor: string;
  source: string;
  target: string;
  kinds: string[];
  counts: Record<string, number>;
  status: PromotionStatus;
  dry_run: boolean;
  note: string;
  rolled_back_at: string | null;
  rollback_available: boolean;
};
