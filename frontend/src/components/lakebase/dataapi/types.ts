// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import type { Tool } from "../types";

export type DataApiState = "disabled" | "missing_binary" | "running" | "starting" | "waiting_database" | "error" | "stopped";
export type RoleMapping = "role" | "user";

/** GET /api/lakebase/{instance}/data-api */
export type DataApiStatus = {
  instance: string;
  enabled: boolean;
  state: DataApiState;
  detail: string;
  pid: number | null;
  started_at: number | null;
  restarts: number;
  last_error: string | null;
  tool: Tool;
  port: number;
  database: string;
  settings: { exposed_schemas: string[]; role_mapping: RoleMapping; max_rows: number; allow_anon: boolean };
  secret_version: number;
  secret_rotated_at: string | null;
  authenticator: string;
  audience: string;
  base_path: string;
};

export type GrantRole = { name: string; pg_role: string };
type Claim = { name: string; description: string };
export type RolesInfo = { mode: RoleMapping; roles: GrantRole[]; claims: Claim[]; precedence: string };

export type ObjectKind = "table" | "view" | "function";

/** One row of GET /api/lakebase/{instance}/data-api/objects */
export type ApiObject = {
  schema: string;
  name: string;
  signature: string;
  kind: ObjectKind;
  /** Direct privileges of each Data API role (Postgres role name -> privileges). */
  grants: Record<string, string[]>;
  public: string[];
  granted: boolean;
  schema_exposed: boolean;
  rls: boolean;
  rls_forced: boolean;
  policies: number;
  warnings: string[];
  recorded: boolean;
  drift: boolean;
};

export type ObjectsPage = { database: string; schema: string; items: ApiObject[]; total: number; limit: number; offset: number };

export type Policy = { name: string; permissive: boolean; roles: string[]; command: string; using: string | null; check: string | null };
type PolicyTemplate = { id: "owner" | "tenant" | "role" | "custom"; label: string; needs: string[]; description: string };
export type RlsInfo = {
  schema: string;
  table: string;
  rls: boolean;
  force: boolean;
  owner: string;
  columns: { name: string; type: string }[];
  policies: Policy[];
  templates: PolicyTemplate[];
  commands: string[];
  roles: GrantRole[];
  claims: Claim[];
};

export const TABLE_PRIVILEGES = ["SELECT", "INSERT", "UPDATE", "DELETE"] as const;
export const FUNCTION_PRIVILEGES = ["EXECUTE"] as const;
