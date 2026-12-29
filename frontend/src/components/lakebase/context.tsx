// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { createContext, useCallback, useContext, useMemo, useState, useSyncExternalStore, type ReactNode } from "react";
import { useFetch } from "@/components/admin/ui";
import { useHasPermission } from "@/components/auth/session";

type InstanceKind = "primary" | "clone" | "remote";

/** Tooltip of every change button that is disabled because the caller lacks engines.manage. */
export const NEEDS_MANAGE = "Changing an instance needs the engines.manage permission. Ask an admin.";

/** One row of GET /api/lakebase/instances. */
export type InstanceSummary = {
  id: string;
  kind: InstanceKind;
  label: string;
  status: string;
  detail: string;
  version: string | null;
  managed: boolean;
  /** Which capabilities exist for this instance (remote servers only have the SQL-level ones), each with the reason when it does not. */
  capabilities: Record<"extensions" | "data_api" | "backups" | "connect" | "activity" | "replication", { available: boolean; reason: string | null }>;
};

type Ctx = {
  /** The selected instance id, e.g. "postgres", "postgres-before-incident" or "postgres:worker-1". */
  id: string;
  /** The id as a URL path segment: use it in `/api/lakebase/${ref}/...` so the wiring check can follow the call. */
  ref: string;
  instance: InstanceSummary | null;
  instances: InstanceSummary[];
  loading: boolean;
  error: string | null;
  /** Whether the caller holds engines.manage: every change to an instance needs it, so the buttons that make one are disabled without it. */
  canManage: boolean;
  select: (id: string) => void;
  reload: () => void;
};

const STORAGE_KEY = "lakehouse.lakebase.instance";
const PRIMARY = "postgres";
const InstanceContext = createContext<Ctx | null>(null);

function subscribeStored(onChange: () => void) {
  window.addEventListener("storage", onChange);
  return () => window.removeEventListener("storage", onChange);
}

/** The instance kept from an earlier visit; the primary on the server and while hydrating, so the first client render matches the server HTML. */
function readStored(): string {
  try { return window.localStorage.getItem(STORAGE_KEY) ?? PRIMARY; } catch { return PRIMARY; }
}

export function InstanceProvider({ children }: { children: ReactNode }) {
  const list = useFetch<{ instances: InstanceSummary[] }>("/api/lakebase/instances", 10000);
  const stored = useSyncExternalStore(subscribeStored, readStored, () => PRIMARY);
  const [picked, setPicked] = useState<string | null>(null);
  const chosen = picked ?? stored;
  const select = useCallback((id: string) => {
    setPicked(id);
    try { window.localStorage.setItem(STORAGE_KEY, id); } catch { /* storage unavailable: the choice lasts until the page is closed */ }
  }, []);
  const instances = useMemo(() => list.data?.instances ?? [], [list.data]);
  // A clone deleted elsewhere, or an id left in storage by an earlier sign-in: fall back to the primary instance.
  const id = instances.length === 0 || instances.some((i) => i.id === chosen) ? chosen : PRIMARY;
  const canManage = useHasPermission("engines.manage");
  const value = useMemo<Ctx>(() => ({
    id, ref: encodeURIComponent(id), instance: instances.find((i) => i.id === id) ?? null, instances,
    loading: !list.data && !list.error, error: list.error, canManage, select, reload: list.reload,
  }), [id, instances, list.data, list.error, canManage, list.reload, select]);
  return <InstanceContext.Provider value={value}>{children}</InstanceContext.Provider>;
}

export function useInstance(): Ctx {
  const ctx = useContext(InstanceContext);
  if (!ctx) throw new Error("useInstance must be used inside the Managed PostgreSQL page");
  return ctx;
}
