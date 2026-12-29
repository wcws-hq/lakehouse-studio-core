// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api } from "@/app/lib";
import { useEngines } from "./useCatalog";

export type WarehouseRow = { id: string; name: string; engine: string; type: string; size: string; state: "Running" | "Starting" | "Stopping" | "Stopped"; last_error: string | null };

export type ComputeOption = {
  /** "wh:<warehouse id>" or "engine:<engine name>". Stored with the tab and the saved query. */
  key: string;
  kind: "warehouse" | "engine";
  name: string;
  engine: string;
  warehouse?: WarehouseRow;
};

const warehouseKey = (id: string) => `wh:${id}`;
export const engineKey = (name: string) => `engine:${name}`;

export type Compute = {
  options: ComputeOption[];
  find: (key: string | null) => ComputeOption | null;
  defaultKey: string;
  loaded: boolean;
  error: string | null;
  reload: () => Promise<void>;
};

/** Where a statement runs: a SQL warehouse (which wraps an engine) or an engine directly. */
export function useCompute(): Compute {
  const engines = useEngines();
  const [warehouses, setWarehouses] = useState<WarehouseRow[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [loaded, setLoaded] = useState(false);
  const timer = useRef<number | undefined>(undefined);

  const reload = useCallback(async () => {
    try {
      setWarehouses(await api<WarehouseRow[]>("/api/warehouses"));
      setError(null);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setLoaded(true);
    }
  }, []);

  useEffect(() => {
    let cancelled = false;
    api<WarehouseRow[]>("/api/warehouses")
      .then((w) => { if (!cancelled) { setWarehouses(w); setError(null); } })
      .catch((e: Error) => { if (!cancelled) setError(e.message); })
      .finally(() => { if (!cancelled) setLoaded(true); });
    return () => { cancelled = true; };
  }, []);
  const transitioning = warehouses.some((w) => w.state === "Starting" || w.state === "Stopping");
  useEffect(() => {
    if (!transitioning) return;
    timer.current = window.setTimeout(() => void reload(), 1500);
    return () => window.clearTimeout(timer.current);
  }, [transitioning, warehouses, reload]);

  const options = useMemo<ComputeOption[]>(() => [
    ...warehouses.map((w) => ({ key: warehouseKey(w.id), kind: "warehouse" as const, name: w.name, engine: w.engine, warehouse: w })),
    ...engines.map((e) => ({ key: engineKey(e), kind: "engine" as const, name: e, engine: e })),
  ], [warehouses, engines]);

  /** The compute a new tab starts with: a running warehouse, else any warehouse, else the first engine. */
  const defaultKey = useMemo(() => {
    const running = warehouses.find((w) => w.state === "Running") ?? warehouses[0];
    return running ? warehouseKey(running.id) : engineKey(engines.includes("duckdb") ? "duckdb" : (engines[0] ?? "duckdb"));
  }, [warehouses, engines]);

  const find = useCallback((key: string | null) => options.find((o) => o.key === key) ?? null, [options]);
  return { options, find, defaultKey, loaded, error, reload };
}


export async function waitForRunning(id: string): Promise<void> {
  const deadline = Date.now() + 180_000;
  for (;;) {
    const w = await api<WarehouseRow>(`/api/warehouses/${id}`);
    if (w.state === "Running") return;
    if (w.state === "Stopped") throw new Error(w.last_error ?? "The warehouse did not start");
    if (Date.now() > deadline) throw new Error("The warehouse did not start in time");
    const { promise, resolve } = Promise.withResolvers<void>();
    setTimeout(resolve, 750);
    await promise;
  }
}

export async function startWarehouse(id: string): Promise<void> {
  await api(`/api/warehouses/${id}/start`, { method: "POST" });
  await waitForRunning(id);
}
