// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "@/app/lib";
import type { MetricHistory, MetricPoint } from "../types";

const RUNS_PER_REQUEST = 100;

/**
 * Step history of the given metrics for the given runs, fetched once per (metric, run) pair and cached for the life of the component.
 * `reload` forgets the cache and fetches again (running runs keep logging).
 */
export function useMetricHistory(experimentId: string, runIds: string[], keys: string[]) {
  const [data, setData] = useState<MetricHistory>({});
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const done = useRef<Set<string>>(new Set());
  const generation = useRef(0);
  const runKey = runIds.join(",");
  const metricKey = keys.join(",");
  const load = useCallback(async () => {
    const ids = runKey ? runKey.split(",") : [];
    const metrics = metricKey ? metricKey.split(",") : [];
    const gen = generation.current;
    const todo = metrics.map((k) => ({ k, runs: ids.filter((id) => !done.current.has(`${k}|${id}`)) })).filter((t) => t.runs.length > 0);
    if (todo.length === 0) return;
    setLoading(true); setError(null);
    try {
      for (const { k, runs } of todo) {
        const merged: Record<string, MetricPoint[]> = {};
        for (let i = 0; i < runs.length; i += RUNS_PER_REQUEST) {
          const chunk = runs.slice(i, i + RUNS_PER_REQUEST);
          const res = await api<MetricHistory>(`/api/experiments/${encodeURIComponent(experimentId)}/metric-history?run_ids=${chunk.map(encodeURIComponent).join(",")}&keys=${encodeURIComponent(k)}`);
          Object.assign(merged, res[k] ?? {});
        }
        if (gen !== generation.current) return;
        runs.forEach((id) => done.current.add(`${k}|${id}`));
        setData((d) => ({ ...d, [k]: { ...(d[k] ?? {}), ...merged } }));
      }
    } catch (e) { setError((e as Error).message); }
    if (gen === generation.current) setLoading(false);
  }, [experimentId, runKey, metricKey]);

  useEffect(() => { void load(); }, [load]);

  const reload = useCallback(() => { done.current = new Set(); generation.current++; setData({}); void load(); }, [load]);
  return { data, loading, error, reload };
}
