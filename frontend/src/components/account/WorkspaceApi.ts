// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect } from "react";
import { api } from "@/app/lib";
import { useFetch } from "@/components/admin/ui";
import type { EnvColor, EnvStatus } from "@/components/env/types";

/** A workspace as served by the account console (`/api/account/workspaces`). */
export type Workspace = {
  slug: string;
  name: string;
  description: string;
  color: EnvColor;
  status: EnvStatus;
  last_error: string | null;
  region: string;
  label: string;
  /** API address of the workspace behind the proxy. */
  url: string;
  created_at: string;
  owner: string;
  protected: boolean;
  read_only: boolean;
  deploy_freeze: boolean;
  suspended: boolean;
  suspended_at: string | null;
  restrict_access: boolean;
  is_default: boolean;
  member_count: number;
  port_offset: number;
  run_schedulers: boolean;
};

export type WorkspaceMember = {
  principal_id: string;
  username: string;
  display_name: string;
  kind: "user" | "service_principal";
  active: boolean;
  roles: string[];
  assigned_at: string;
  assigned_by: string;
};

export type MemberCandidate = { id: string; username: string; display_name: string; kind: "user" | "service_principal" };
export type MembersResponse = { items: WorkspaceMember[]; candidates: MemberCandidate[]; roles: string[] };

/** The 30-day usage of one workspace as in `/api/account/usage/summary`; any figure is null when the account did not record it. */
export type WorkspaceUsage = {
  slug: string;
  queries_30d: number | null;
  compute_hours_30d: number | null;
};

export type UsageSummary = { items: WorkspaceUsage[] };

/** `/api/account/usage/workspaces/{slug}`: the summary figures plus the breakdown behind them. Hours are hours and costs are USD estimates. */
export type WorkspaceUsageDetail = WorkspaceUsage & {
  queries: number | null;
  failed_queries: number | null;
  users: number | null;
  job_runs: number | null;
  failed_job_runs: number | null;
  estimated_cost: number | null;
  unavailable: string[];
  notes: string[];
  warehouses: { id: string; name: string; size: string | null; type: string | null; state: string | null; hours: number | null; estimated_cost: number | null }[];
};

const POLL_MS = 2000;

/** Calls `reload` every couple of seconds while `active` (a workspace is starting). */
function useReloadWhile(active: boolean, reload: () => void) {
  useEffect(() => {
    if (!active) return;
    const id = setInterval(reload, POLL_MS);
    return () => clearInterval(id);
  }, [active, reload]);
}

/** The workspaces of the account, refreshed while one of them is starting. */
export function useWorkspaces() {
  const { data, error, reload } = useFetch<{ items: Workspace[] }>("/api/account/workspaces");
  useReloadWhile(!!data?.items.some((w) => w.status === "starting"), reload);
  return { items: data?.items ?? null, error, reload };
}

/** One workspace, refreshed while it is starting. */
export function useWorkspace(slug: string) {
  const { data, error, reload } = useFetch<Workspace>(`/api/account/workspaces/${encodeURIComponent(slug)}`);
  useReloadWhile(data?.status === "starting", reload);
  return { workspace: data, error, reload };
}

/** Make `slug` the workspace this browser uses, then open the workspace home page (a full page load, so every store starts fresh). */
export async function openWorkspace(slug: string): Promise<void> {
  await api("/api/environments/switch", { method: "POST", body: JSON.stringify({ slug }) });
  window.location.assign(new URL("/", window.location.origin).href);
}

export function setSuspended(slug: string, suspended: boolean): Promise<Workspace> {
  return api<Workspace>(`/api/account/workspaces/${encodeURIComponent(slug)}/${suspended ? "suspend" : "resume"}`, { method: "POST" });
}

export function patchWorkspace(slug: string, patch: Partial<Pick<Workspace, "name" | "description" | "color" | "label" | "region" | "restrict_access">>): Promise<Workspace> {
  return api<Workspace>(`/api/account/workspaces/${encodeURIComponent(slug)}`, { method: "PATCH", body: JSON.stringify(patch) });
}
