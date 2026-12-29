// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect } from "react";
import { api } from "@/app/lib";
import { useFetch } from "@/components/admin/ui";

export type MetastoreState = "running" | "stopped" | "starting" | "installing" | "not_installed" | "error";

export type MetastoreWorkspace = { slug: string; name: string; attached_at: string; attached_by: string };

/** A shared Unity Catalog metastore as served by `/api/account/metastores`. */
export type Metastore = {
  id: string;
  name: string;
  region: string;
  comment: string;
  owner: string;
  state: MetastoreState;
  detail: string;
  port: number;
  storage_root: string;
  workspaces: MetastoreWorkspace[];
  created_at: string;
  created_by: string;
  version: string;
  installed: boolean;
  java_major: number | null;
  url: string;
  /** Null while the server is not running. */
  catalog_count: number | null;
};

export type MetastoreCatalog = { name: string; comment: string | null; owner: string | null; created_at: number | null; schemas: string[] };
export type MetastoreGrant = { fqn: string; principal: string; privilege: string; granted_at: string; granted_by: string };
export type AvailableWorkspace = { slug: string; name: string; attached: boolean; other_metastore: string | null };

/** One metastore with its catalogs, grants, log and the workspaces it can be attached to. */
export type MetastoreDetail = Metastore & {
  catalogs: MetastoreCatalog[];
  log: string[];
  grants: MetastoreGrant[];
  owners: Record<string, string>;
  available_workspaces: AvailableWorkspace[];
  notes: string[];
};

const POLL_MS = 2500;
const TRANSIENT: MetastoreState[] = ["starting", "installing"];

/** Calls `reload` every couple of seconds while `active` (a metastore server is starting or installing). */
function useReloadWhile(active: boolean, reload: () => void) {
  useEffect(() => {
    if (!active) return;
    const id = setInterval(reload, POLL_MS);
    return () => clearInterval(id);
  }, [active, reload]);
}

/** The metastores of the account, refreshed while one of them is starting. */
export function useMetastores() {
  const { data, error, reload } = useFetch<{ items: Metastore[] }>("/api/account/metastores");
  useReloadWhile(!!data?.items.some((m) => TRANSIENT.includes(m.state)), reload);
  return { items: data?.items ?? null, error, reload };
}

/** One metastore in full, refreshed while it is starting. */
export function useMetastore(id: string) {
  const { data, error, reload } = useFetch<MetastoreDetail>(`/api/account/metastores/${encodeURIComponent(id)}`);
  useReloadWhile(!!data && TRANSIENT.includes(data.state), reload);
  return { metastore: data, error, reload };
}

const base = (id: string) => `/api/account/metastores/${encodeURIComponent(id)}`;

export function startMetastore(id: string): Promise<Metastore> {
  return api<Metastore>(`${base(id)}/start`, { method: "POST" });
}

export function stopMetastore(id: string): Promise<Metastore> {
  return api<Metastore>(`${base(id)}/stop`, { method: "POST" });
}

export function patchMetastore(id: string, patch: Partial<Pick<Metastore, "name" | "region" | "comment" | "owner">>): Promise<MetastoreDetail> {
  return api<MetastoreDetail>(base(id), { method: "PATCH", body: JSON.stringify(patch) });
}

export function attachWorkspace(id: string, slug: string): Promise<MetastoreDetail> {
  return api<MetastoreDetail>(`${base(id)}/attachments/${encodeURIComponent(slug)}`, { method: "POST" });
}

export function detachWorkspace(id: string, slug: string): Promise<MetastoreDetail> {
  return api<MetastoreDetail>(`${base(id)}/attachments/${encodeURIComponent(slug)}`, { method: "DELETE" });
}
