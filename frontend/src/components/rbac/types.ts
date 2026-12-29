// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import type { Entitlement } from "@/components/admin/types";

/** Shapes of the /api/rbac REST API (see backend/app/routers/rbac.py). */

export type Risk = "low" | "medium" | "high" | "critical";
export type RoleKind = "system" | "preset" | "custom" | "migrated";
export type ScopeType = "account" | "workspace";
export type Effect = "allow" | "deny";
export type AssignmentSource = "manual" | "sso" | "migrated" | "config" | (string & {});
export type PrincipalKind = "user" | "service_principal" | "group";

export type RbacArea = { id: string; label: string; description: string };
export type RbacPermission = { key: string; area: string; label: string; description: string; risk: Risk; account: boolean };
export type ObjectKind = { kind: string; label: string; levels: string[]; shared: string | null; follows_setting: boolean; parent: string | null };
export type RbacSettings = { require_admin_approval: boolean; max_assignment_days: number };
/** An entitlement as the registry describes it: a named bundle of permissions. */
export type RegistryEntitlement = { name: string; label: string; description: string; permissions: string[]; risk: Risk };
/** One entitlement with the roles that include it whole and who holds an explicit grant of it here (GET /api/rbac/entitlements). */
export type EntitlementOverview = RegistryEntitlement & { roles: string[]; explicit: { id: string; name: string; kind: "principal" | "group" }[] };

export type Registry = {
  areas: RbacArea[];
  permissions: RbacPermission[];
  risks: Risk[];
  object_kinds: ObjectKind[];
  scope_types: ScopeType[];
  workspaces: { slug: string; name: string }[];
  entitlements: RegistryEntitlement[];
  protected_roles: string[];
  active_workspace: string;
  settings: RbacSettings;
};

export type RoleUsage = { assignments: number; users: number; groups: number; service_principals: number };

export type RbacRole = {
  id: string;
  name: string;
  description: string;
  permissions: string[];
  builtin: boolean;
  kind: RoleKind;
  version: number;
  risk: Risk;
  updated_at: string | null;
  updated_by: string | null;
  usage: RoleUsage;
  /** The entitlements this role holds whole (the roles page shows a role as the entitlements it carries). */
  entitlements: string[];
};

/** The slice of a role the badge needs. */
export type RoleRef = { id: string; name: string; kind?: RoleKind; risk?: Risk };

export type RoleUsageItem = {
  assignment_id: string;
  principal_id: string;
  principal_kind: PrincipalKind;
  name: string;
  scope_type: ScopeType;
  scope_id: string;
  effect: Effect;
  expires_at: string | null;
  source: AssignmentSource;
};
export type RoleUsageDetail = RoleUsage & { items: RoleUsageItem[] };

export type RoleVersion = {
  version: number;
  name: string;
  description: string;
  permissions: string[];
  changed_by: string | null;
  changed_at: string;
  note: string;
  added: string[];
  removed: string[];
};

export type ImpactUser = { id: string; username: string; kind: PrincipalKind; gains: string[]; loses: string[] };
export type RoleImpact = { role: string; users: ImpactUser[]; groups: { id: string; name: string }[]; user_count: number; group_count: number; summary: string };

export type Assignment = {
  id: string;
  principal_id: string;
  principal_kind: PrincipalKind;
  principal_name: string;
  principal_display: string;
  principal_active: boolean;
  role_id: string;
  role_name: string;
  role_kind: RoleKind;
  risk: Risk;
  scope_type: ScopeType;
  scope_id: string;
  effect: Effect;
  expires_at: string | null;
  expired: boolean;
  created_by: string | null;
  created_at: string;
  source: AssignmentSource;
  note: string;
  protected: boolean;
};

export type AssignmentFilter = { principal_id?: string; role_id?: string; scope_type?: ScopeType; scope_id?: string; include_expired?: boolean };

export type Approval = {
  id: string;
  created_at: string;
  requested_by: string;
  requested_by_id: string;
  summary: string;
  status: "pending" | "approved" | "rejected";
  decided_by: string | null;
  decided_at: string | null;
  reason: string | null;
  payload: { holder_id: string; role_id: string; scope_type: ScopeType; scope_id: string; expires_at: string | null; note: string; source: string };
};

export type AssignmentRequest = {
  principal_id: string;
  role_id: string;
  scope_type: ScopeType;
  scope_id: string | null;
  effect: Effect;
  expires_at?: string;
  days?: number;
  note?: string;
};

export type AssignmentResult = Assignment | { pending: Approval };
export type BulkResult = { created: number; pending: number; failed: { principal_id: string; error: string }[] };

export type ExplainStep = {
  part: "permission" | "object";
  step: string;
  effect: "grant" | "deny" | "cap" | "info";
  text: string;
  role?: string;
  /** The entitlement a hidden entitlement role stands for, when the step is an explicit grant of one. */
  entitlement?: string | null;
  scope_type?: ScopeType;
  scope_id?: string;
  via?: string[];
  expires_at?: string | null;
  source?: string;
};

export type Explanation = {
  allowed: boolean;
  reason: string;
  principal: { id: string; username: string; kind?: PrincipalKind; display_name?: string };
  workspace: string;
  permission: string | null;
  object: { kind: string; id: string; chain: { kind: string; id: string }[] } | null;
  needed: string | null;
  chain: ExplainStep[];
  /** The entitlements the person holds in the workspace. */
  entitlements?: string[];
};

export type ExplainQuery = { principal_id: string; permission?: string; kind?: string; object?: string; needed?: string; workspace?: string };

export type PermissionSource = { role: string; scope_type: ScopeType; scope_id: string; via: string[]; expires_at: string | null };
export type EffectiveAssignment = PermissionSource & { id: string; role_id: string; effect: Effect; source: AssignmentSource };

export type EffectivePrincipal = {
  principal: { id: string; username: string; display_name?: string; kind: PrincipalKind };
  workspace: string;
  active: boolean;
  owner: boolean;
  permissions: string[];
  risk: Risk;
  sources: Record<string, PermissionSource[]>;
  denied: string[];
  roles: { id: string; name: string }[];
  entitlements: Entitlement[];
  groups: { id: string; name: string; via: string[] }[];
  assignments: EffectiveAssignment[];
};

export type ObjectHolder = { id: string; username: string; display_name: string; kind: PrincipalKind; reason: string; evidence?: string };
export type EffectiveObject = { kind: string; object: string; needed: string | null; levels: string[]; chain: { kind: string; id: string }[]; principals: ObjectHolder[] };

export type ReviewFlag = "admin" | "stale" | "never_used" | "expires_soon" | "expired" | "inactive";
export type ReviewItem = {
  principal_id: string;
  username: string;
  display_name: string;
  kind: PrincipalKind;
  active: boolean;
  role: string;
  effect: Effect;
  /** "object" rows are access-list entries: `role` is the level and `scope_id` is `kind:id` of the object. */
  scope_type: ScopeType | "object";
  scope_id: string;
  via: string[];
  source: AssignmentSource;
  expires_at: string | null;
  granted_by: string | null;
  granted_at: string | null;
  risk: Risk;
  last_used: string | null;
  assignment_id: string | null;
  flags: ReviewFlag[];
};
export type Review = { items: ReviewItem[]; count: number; flagged: number };

export type GroupNode = {
  id: string;
  name: string;
  description: string;
  source: string;
  external_id: string | null;
  member_count: number;
  owners: { id: string; username: string; display_name: string }[];
  roles: { id: string; name: string }[];
  can_manage_members: boolean;
  children: GroupNode[];
};
export type GroupTree = { roots: GroupNode[]; owned: string[] };

export type TableAccessMode = "open" | "grants";
export type DataAccess = { mode: TableAccessMode; modes: Record<TableAccessMode, string>; default_for_new_workspaces: TableAccessMode; can_change: boolean };
export type DataAccessGrant = { object: string; kind: string; principal: string; privileges: string[] };
export type DataAccessPreview = {
  current: TableAccessMode; target: TableAccessMode; changes: boolean;
  catalogs: number; schemas: number; tables: number; tables_without_restriction: number; tables_with_restriction: number; people_with_data_access: number;
  becomes_restricted: number; becomes_open: number; grants_to_create: DataAccessGrant[]; restricted_after_migration: number; summary: string;
};
export type DataAccessResult = DataAccessPreview & { applied: boolean; grants_created?: number; mode?: TableAccessMode };

export type WorkspaceVisibilityMode = "private" | "open";
export type WorkspaceVisibilityCounts = { folders: number; notebooks: number; queries: number; dashboards: number; without_creator: number };
export type WorkspaceVisibility = { mode: WorkspaceVisibilityMode; modes: Record<WorkspaceVisibilityMode, string>; default: WorkspaceVisibilityMode; counts: WorkspaceVisibilityCounts };
export type WorkspaceVisibilityPreview = WorkspaceVisibilityCounts & { current: WorkspaceVisibilityMode; target: WorkspaceVisibilityMode; changes: boolean; summary: string };
export type WorkspaceVisibilityResult = WorkspaceVisibilityPreview & { applied: boolean; mode: WorkspaceVisibilityMode };
