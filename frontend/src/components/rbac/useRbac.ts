// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useMemo, useState } from "react";
import { API, api, responseError } from "@/app/lib";
import { useCanReadDirectory, useFetch } from "@/components/admin/ui";
import type {
  Approval, Assignment, AssignmentFilter, AssignmentRequest, AssignmentResult, BulkResult, EffectiveObject, EffectivePrincipal, Explanation, ExplainQuery,
  PrincipalKind, RbacRole, RbacSettings, Registry, RoleImpact, DataAccessPreview, DataAccessResult, TableAccessMode,
  WorkspaceVisibilityMode, WorkspaceVisibilityPreview, WorkspaceVisibilityResult,
} from "./types";

const qs = (params: Record<string, string | number | boolean | null | undefined>) => {
  const q = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) if (v !== undefined && v !== null && v !== "") q.set(k, String(v));
  const s = q.toString();
  return s ? `?${s}` : "";
};
const json = (body: unknown) => JSON.stringify(body);

/** Plain fetch helpers for the /api/rbac writes and one-off reads (lists are loaded by the hooks below). Failures raise ApiError (mutating calls also toast). */
export const rbacApi = {
  createRole: (body: { name: string; description: string; permissions: string[] }) => api<RbacRole>("/api/rbac/roles", { method: "POST", body: json(body) }),
  updateRole: (id: string, body: { name?: string; description?: string; permissions?: string[]; note?: string }) => api<RbacRole>(`/api/rbac/roles/${id}`, { method: "PATCH", body: json(body) }),
  deleteRole: (id: string, reassignTo?: string) => api<{ ok: boolean }>(`/api/rbac/roles/${id}${qs({ reassign_to: reassignTo })}`, { method: "DELETE" }),
  cloneRole: (id: string, name?: string) => api<RbacRole>(`/api/rbac/roles/${id}/clone`, { method: "POST", body: json({ name }) }),
  roleImpact: (id: string, permissions: string[] | null) => api<RoleImpact>(`/api/rbac/roles/${id}/impact`, { method: "POST", body: json({ permissions }) }),

  assign: (body: AssignmentRequest) => api<AssignmentResult>("/api/rbac/assignments", { method: "POST", body: json(body) }),
  assignBulk: (body: Omit<AssignmentRequest, "principal_id"> & { principal_ids: string[] }) => api<BulkResult>("/api/rbac/assignments/bulk", { method: "POST", body: json(body) }),
  updateAssignment: (id: string, body: { expires_at?: string; days?: number; clear_expiry?: boolean; note?: string }) => api<Assignment>(`/api/rbac/assignments/${id}`, { method: "PATCH", body: json(body) }),
  removeAssignment: (id: string) => api<{ ok: boolean }>(`/api/rbac/assignments/${id}`, { method: "DELETE" }),

  decide: (id: string, approve: boolean, reason: string) => api<Approval>(`/api/rbac/approvals/${id}/decision`, { method: "POST", body: json({ approve, reason }) }),
  saveSettings: (body: Partial<RbacSettings>) => api<RbacSettings>("/api/rbac/settings", { method: "PUT", body: json(body) }),

  explain: (q: ExplainQuery) => api<Explanation>(`/api/rbac/explain${qs({ ...q })}`),
  effectivePrincipal: (pid: string, workspace?: string) => api<EffectivePrincipal>(`/api/rbac/effective/principal/${pid}${qs({ workspace })}`),
  effectiveObject: (kind: string, object: string, needed?: string, workspace?: string) => api<EffectiveObject>(`/api/rbac/effective/object${qs({ kind, object, needed, workspace })}`),

  previewDataAccess: (mode: TableAccessMode) => api<DataAccessPreview>("/api/rbac/data-access/preview", { method: "POST", body: json({ mode }), quiet: true }),
  setDataAccess: (mode: TableAccessMode, migrate: boolean) => api<DataAccessResult>("/api/rbac/data-access", { method: "PUT", body: json({ mode, migrate, dry_run: false }) }),

  previewWorkspaceVisibility: (mode: WorkspaceVisibilityMode) => api<WorkspaceVisibilityPreview>("/api/rbac/workspace-visibility/preview", { method: "POST", body: json({ mode }), quiet: true }),
  setWorkspaceVisibility: (mode: WorkspaceVisibilityMode) => api<WorkspaceVisibilityResult>("/api/rbac/workspace-visibility", { method: "PUT", body: json({ mode, dry_run: false }) }),

  setGroupOwners: (gid: string, owners: string[]) => api<unknown>(`/api/rbac/groups/${gid}/owners`, { method: "PUT", body: json({ owners }) }),
  changeGroupMembers: (gid: string, change: { add?: string[]; remove?: string[] }) => api<unknown>(`/api/rbac/groups/${gid}/members`, { method: "POST", body: json(change) }),
  setGroupChildren: (gid: string, children: string[]) => api<unknown>(`/api/rbac/groups/${gid}/children`, { method: "PUT", body: json({ children }) }),

  /** Saves GET /api/rbac/reviews.csv through a browser download, authenticated by the session cookie. */
  async downloadReviewsCsv(workspace?: string): Promise<void> {
    const res = await fetch(`${API}/api/rbac/reviews.csv${qs({ workspace })}`, { credentials: "include" });
    if (!res.ok) throw await responseError(res);
    const url = URL.createObjectURL(await res.blob());
    const a = document.createElement("a");
    a.href = url;
    a.download = "access-review.csv";
    a.click();
    URL.revokeObjectURL(url);
  },
};

/** The permission and object registry: areas, permissions with risk and plain descriptions, object kinds with levels, workspaces, settings. */
export function useRegistry() {
  return useFetch<Registry>("/api/rbac/registry");
}

export function useRoles() {
  return useFetch<RbacRole[]>("/api/rbac/roles");
}

/** Role assignments, optionally filtered. A null filter disables the request (for pages that wait for a choice). */
export function useAssignments(filter: AssignmentFilter | null) {
  return useFetch<Assignment[]>(filter ? `/api/rbac/assignments${qs({ ...filter })}` : null);
}

/** The approval settings (require_admin_approval, max_assignment_days). */
export function useRbacSettings() {
  return useFetch<RbacSettings>("/api/rbac/settings");
}

/** Approval requests, optionally only those in one status ("pending", "approved", "rejected"). */
export function useApprovals(status?: string) {
  return useFetch<Approval[]>(`/api/rbac/approvals${qs({ status })}`);
}

/** Explain a decision. A null query disables the request. */
export function useExplain(query: ExplainQuery | null) {
  return useFetch<Explanation>(query ? `/api/rbac/explain${qs({ ...query })}` : null);
}

export type PrincipalOption = { id: string; kind: PrincipalKind; name: string; display: string };
type PrincipalRow = { id: string; username?: string; name?: string; display_name?: string };

/** Everyone a role can be given to: users, service principals and groups, as one searchable list. Needs identity.read: without it nothing is fetched and `denied` is true. */
export function usePrincipals() {
  const canRead = useCanReadDirectory();
  const users = useFetch<PrincipalRow[]>(canRead ? "/api/settings/users" : null);
  const sps = useFetch<PrincipalRow[]>(canRead ? "/api/settings/service-principals" : null);
  const groups = useFetch<PrincipalRow[]>(canRead ? "/api/settings/groups" : null);
  const options = useMemo<PrincipalOption[]>(() => {
    const one = (rows: PrincipalRow[] | null, kind: PrincipalKind): PrincipalOption[] =>
      (rows ?? []).map((r) => ({ id: r.id, kind, name: r.username ?? r.name ?? r.id, display: r.display_name || r.username || r.name || r.id }));
    return [...one(users.data, "user"), ...one(sps.data, "service_principal"), ...one(groups.data, "group")];
  }, [users.data, sps.data, groups.data]);
  const error = users.error ?? sps.error ?? groups.error;
  const reload = () => { users.reload(); sps.reload(); groups.reload(); };
  return { options, loading: canRead === null || (canRead && !error && (!users.data || !sps.data || !groups.data)), denied: canRead === false, error, reload };
}

/** Whether the signed-in person may manage identity (admin.manage or identity.manage). Null until the answer arrives. */
export function useCanManageIdentity(): boolean | null {
  const me = useFetch<{ permissions?: string[] }>("/api/settings/whoami");
  if (!me.data) return null;
  const perms = me.data.permissions ?? [];
  return perms.includes("admin.manage") || perms.includes("identity.manage");
}

/** The signed-in person (id, username) for self checks. */
export function useMe() {
  return useFetch<{ id: string; username: string; permissions?: string[] }>("/api/settings/whoami");
}

/** Run an async loader when `key` changes; null key means idle. Used for results that are not plain GETs (impact previews). `reload` runs the loader again (a Retry). */
export function useAsync<T>(key: string | null, load: () => Promise<T>) {
  const [state, setState] = useState<{ key: string | null; data: T | null; error: string | null }>({ key: null, data: null, error: null });
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    if (key === null) return;
    let alive = true;
    load().then((data) => { if (alive) setState({ key, data, error: null }); }).catch((e: Error) => { if (alive) setState({ key, data: null, error: e.message }); });
    return () => { alive = false; };
    // The key identifies the request; the loader closure is rebuilt on every render.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key, attempt]);
  const reload = () => { setState({ key: null, data: null, error: null }); setAttempt((n) => n + 1); };
  const current = state.key === key && key !== null;
  return { data: current ? state.data : null, error: current ? state.error : null, loading: key !== null && !current, reload };
}
