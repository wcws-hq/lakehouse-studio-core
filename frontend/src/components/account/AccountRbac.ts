// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useMemo } from "react";
import { api } from "@/app/lib";
import { useFetch } from "@/components/admin/ui";
import type { AccountPrincipal } from "./IdentityTypes";
import type { Approval, Assignment, AssignmentFilter, AssignmentRequest, AssignmentResult, BulkResult, RbacRole, Registry, RoleImpact } from "@/components/rbac/types";

/** The account-level slice of the registry the console needs. */
export type AccountRegistry = Pick<Registry, "areas" | "permissions" | "risks" | "scope_types" | "workspaces" | "protected_roles" | "settings">;

const ACCOUNT_RBAC = "/api/account/rbac";
const json = (body: unknown) => JSON.stringify(body);
const qs = (params: Record<string, string | boolean | undefined>) => {
  const q = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) if (v !== undefined && v !== "") q.set(k, String(v));
  const s = q.toString();
  return s ? `?${s}` : "";
};

/** Roles and assignments of the whole account (the control plane), same shapes as the workspace /api/rbac routes. */
export const accountRbacApi = {
  createRole: (body: { name: string; description: string; permissions: string[] }) => api<RbacRole>(`${ACCOUNT_RBAC}/roles`, { method: "POST", body: json(body) }),
  updateRole: (id: string, body: { name?: string; description?: string; permissions?: string[]; note?: string }) => api<RbacRole>(`${ACCOUNT_RBAC}/roles/${id}`, { method: "PATCH", body: json(body) }),
  deleteRole: (id: string, reassignTo?: string) => api<{ ok: boolean }>(`${ACCOUNT_RBAC}/roles/${id}${qs({ reassign_to: reassignTo })}`, { method: "DELETE" }),
  cloneRole: (id: string, name: string) => api<RbacRole>(`${ACCOUNT_RBAC}/roles/${id}/clone`, { method: "POST", body: json({ name }) }),
  roleImpact: (id: string, permissions: string[]) => api<RoleImpact>(`${ACCOUNT_RBAC}/roles/${id}/impact`, { method: "POST", body: json({ permissions }) }),
  assign: (body: AssignmentRequest) => api<AssignmentResult>(`${ACCOUNT_RBAC}/assignments`, { method: "POST", body: json(body) }),
  assignBulk: (body: Omit<AssignmentRequest, "principal_id"> & { principal_ids: string[] }) => api<BulkResult>(`${ACCOUNT_RBAC}/assignments/bulk`, { method: "POST", body: json(body) }),
  updateAssignment: (id: string, body: { expires_at?: string; days?: number; clear_expiry?: boolean; note?: string }) => api<Assignment>(`${ACCOUNT_RBAC}/assignments/${id}`, { method: "PATCH", body: json(body) }),
  removeAssignment: (id: string) => api<{ ok: boolean }>(`${ACCOUNT_RBAC}/assignments/${id}`, { method: "DELETE" }),
  decide: (id: string, approve: boolean, reason: string) => api<Approval>(`${ACCOUNT_RBAC}/approvals/${id}/decision`, { method: "POST", body: json({ approve, reason }) }),
};

export const useAccountRegistry = () => useFetch<AccountRegistry>(`${ACCOUNT_RBAC}/registry`);
export const useAccountRoles = () => useFetch<RbacRole[]>(`${ACCOUNT_RBAC}/roles`);
export const useAccountAssignments = (filter: AssignmentFilter) => useFetch<Assignment[]>(`${ACCOUNT_RBAC}/assignments${qs({ ...filter })}`);
export const useAccountApprovals = () => useFetch<Approval[]>(`${ACCOUNT_RBAC}/approvals`);

export type PrincipalItem = { id: string; label: string; sub: string; kind: "user" | "service_principal" | "group" };

/** Users, service principals and groups of the account as one list to pick assignees from. */
export function useAccountPrincipals() {
  const users = useFetch<AccountPrincipal[]>("/api/account/users");
  const sps = useFetch<AccountPrincipal[]>("/api/account/service-principals");
  const groups = useFetch<{ id: string; name: string }[]>("/api/account/groups");
  const items = useMemo<PrincipalItem[]>(() => [
    ...(users.data ?? []).filter((u) => u.active).map((u) => ({ id: u.id, label: u.display_name || u.username, sub: u.username, kind: "user" as const })),
    ...(sps.data ?? []).filter((s) => s.active).map((s) => ({ id: s.id, label: s.display_name || s.username, sub: "service principal", kind: "service_principal" as const })),
    ...(groups.data ?? []).map((g) => ({ id: g.id, label: g.name, sub: "group", kind: "group" as const })),
  ], [users.data, sps.data, groups.data]);
  return { items, error: users.error ?? sps.error ?? groups.error, loading: !users.data || !sps.data || !groups.data };
}
