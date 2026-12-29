// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useCallback, useEffect, useState } from "react";
import { api } from "@/app/lib";

/** GET a JSON path, optionally every `interval` ms. `path` null pauses. `reload` refetches now. */
export function useLoad<T>(path: string | null, interval: number | null | ((data: T | null) => number | null) = null) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [tick, setTick] = useState(0);
  const reload = useCallback(() => setTick((t) => t + 1), []);
  const ms = typeof interval === "function" ? interval(data) : interval;

  useEffect(() => {
    if (!path) return;
    let alive = true;
    const load = () => api<T>(path).then(
      (d) => { if (alive) { setData(d); setError(null); } },
      (e: unknown) => { if (alive) setError(e instanceof Error ? e.message : String(e)); },
    );
    load();
    const timer = ms ? setInterval(load, ms) : undefined;
    return () => { alive = false; clearInterval(timer); };
  }, [path, ms, tick]);

  return { data, error, reload };
}

export function errText(e: unknown): string {
  return e instanceof Error ? e.message : String(e);
}
