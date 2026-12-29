// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

type Ref = { id: string; name: string };

/** Where an entitlement comes from: an explicit grant (`direct`, or `group` when a group holds it), a role whose permissions cover its bundle, or being the owner. */
export type EntitlementSource =
  | { kind: "direct" | "group"; via: string[]; scope_type: string; scope_id: string }
  | { kind: "role"; roles: { role: string; via: string[] }[] }
  | { kind: "owner" };

/** One entitlement a person, service principal or group holds in the current workspace. `direct`: an explicit grant on the holder itself. `inherited`: something else gives it too. */
export type Entitlement = { name: string; label: string; description: string; sources: EntitlementSource[]; direct: boolean; inherited: boolean };

export type Principal = {
  id: string;
  kind: "user" | "service_principal";
  username: string;
  display_name: string;
  active: boolean;
  created_at: string;
  groups: (Ref & { source?: "manual" | "sso" })[];
  roles: Ref[];
  entitlements: Entitlement[];
  permissions?: string[];
};

type GroupMember = { id: string; kind: Principal["kind"]; username: string; display_name: string; source: "manual" | "sso" };

export type Group = {
  id: string;
  name: string;
  description: string;
  created_at: string;
  members: GroupMember[];
  roles: Ref[];
  entitlements: Entitlement[];
  external_id: string | null;
  source: string;
  child_groups: (Ref & { source: "manual" | "sso" })[];
  parents: Ref[];
  owners: { id: string; username: string; display_name: string }[];
};

export type Role = { id: string; name: string; description: string; permissions: string[]; builtin: boolean };

type SettingDef = {
  key: string;
  label: string;
  type: "string" | "int" | "bool" | "enum";
  help: string;
  options?: string[];
  min?: number;
  max?: number;
};

export type WorkspaceSettings = { definitions: SettingDef[]; values: Record<string, string | number | boolean> };

export type AuditItem = {
  id: number;
  ts: string;
  actor: string;
  action: string;
  target_type: string | null;
  target_id: string | null;
  target_name: string | null;
  details: Record<string, unknown> | null;
  outcome: string;
  /** The `X-Trace-Id` of the request that made the change, when there was one. */
  trace_id?: string | null;
};

export type AuditPage = { items: AuditItem[]; total: number; actors: string[] };
