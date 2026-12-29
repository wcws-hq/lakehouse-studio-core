// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useCallback, useEffect, useState, useSyncExternalStore } from "react";
import { api } from "@/app/lib";
import { toast } from "@/components/shell";
import type { GraphStatus, Meta } from "./types";

let metaPromise: Promise<Meta> | null = null;

/** Entity and relationship vocabulary (labels, which relationships carry dependence). Fetched once per page load. */
export function useMeta(): { meta: Meta | null; error: string | null } {
  const [state, setState] = useState<{ meta: Meta | null; error: string | null }>({ meta: null, error: null });
  useEffect(() => {
    let live = true;
    metaPromise ??= api<Meta>("/api/graph/meta").catch((e) => { metaPromise = null; throw e; });
    metaPromise.then((m) => { if (live) setState({ meta: m, error: null }); })
      .catch((e) => { if (live) setState({ meta: null, error: e instanceof Error ? e.message : "The request failed." }); });
    return () => { live = false; };
  }, []);
  return state;
}

/** What the signed-in person may change: the glossary and a refresh need catalog.write, the refresh schedule needs admin.manage. */
export function usePermissions(): { canWrite: boolean; isAdmin: boolean; loaded: boolean } {
  const [perms, setPerms] = useState<string[] | null>(null);
  useEffect(() => {
    let live = true;
    api<{ permissions?: string[] }>("/api/settings/whoami").then((r) => { if (live) setPerms(r.permissions ?? []); }).catch(() => { if (live) setPerms([]); });
    return () => { live = false; };
  }, []);
  return { canWrite: !!perms?.includes("catalog.write"), isAdmin: !!perms?.includes("admin.manage"), loaded: perms !== null };
}

// ------------------------------------------------------------------ refresh (module level, so the toast outlives the page that started it)

let version = 0;
let running = false;
const listeners = new Set<() => void>();
const bump = () => { version += 1; listeners.forEach((l) => l()); };
const subscribe = (l: () => void) => { listeners.add(l); return () => { listeners.delete(l); }; };

/** Increases whenever a refresh finishes; effects that load graph data depend on it. */
export function useGraphVersion(): number {
  return useSyncExternalStore(subscribe, () => version, () => 0);
}

const STEP_LABEL: Record<string, string> = {
  lineage: "Reading tables and lineage", history: "Reading SQL history", warehouse: "Reading tables and columns", dbt: "Reading dbt", readers: "Reading notebooks, queries and dashboards",
  jobs: "Reading jobs", agents: "Reading agents", serving: "Reading endpoints and features", mlflow: "Reading models", vector: "Reading search indexes",
  discover: "Reading tags, domains and certifications", similarity: "Finding similar tables", save: "Saving the graph",
};

const TOAST_ID = "graph-refresh";

/** Starts a refresh and keeps a loading toast up to date until it ends. The server raises the result notification (graph.refreshed). */
export async function refreshGraph(): Promise<void> {
  if (running) return;
  running = true;
  toast.loading("Refreshing the knowledge graph", { id: TOAST_ID });
  try {
    let status = await api<GraphStatus>("/api/graph/refresh", { method: "POST" });
    while (status.running) {
      await new Promise((r) => setTimeout(r, 1200));
      status = await api<GraphStatus>("/api/graph/status", { quiet: true });
      if (status.running) toast.loading(STEP_LABEL[status.step ?? ""] ?? "Refreshing the knowledge graph", { id: TOAST_ID });
    }
    toast.dismiss(TOAST_ID);
    if (status.last?.status === "failed") toast.error(status.last.errors.at(-1) ?? "The refresh failed", { key: "graph-refresh-failed" });
  } catch (e) {
    toast.dismiss(TOAST_ID);
    toast.error(e);
  } finally {
    running = false;
    bump();
  }
}

/** Build status; polled every 2 s while a build runs (including one the scheduler started), re-read after every refresh from this page. */
export function useGraphStatus(): { status: GraphStatus | null; failed: boolean; reload: () => void } {
  const [status, setStatus] = useState<GraphStatus | null>(null);
  const [failed, setFailed] = useState(false);
  const v = useGraphVersion();
  const [tick, setTick] = useState(0);
  const isRunning = status?.running ?? false;
  useEffect(() => {
    let live = true;
    const load = () => api<GraphStatus>("/api/graph/status", { quiet: true }).then((s) => { if (live) { setStatus(s); setFailed(false); } }).catch(() => { if (live) setFailed(true); });
    void load();
    const id = isRunning ? setInterval(load, 2000) : undefined;
    return () => { live = false; clearInterval(id); };
  }, [v, tick, isRunning]);
  return { status, failed, reload: useCallback(() => setTick((t) => t + 1), []) };
}
