// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "@/app/lib";

/**
 * Fetch a JSON endpoint and keep re-fetching every `intervalMs` for as long as `keepPolling(data)` is true
 * (for example while an index is building or an eval run is going). A failed poll is retried while polling was active.
 */
export function usePoll<T>(path: string | null, intervalMs: number, keepPolling: (data: T) => boolean) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [tick, setTick] = useState(0);
  const keep = useRef(keepPolling);
  useEffect(() => { keep.current = keepPolling; });

  useEffect(() => {
    if (!path) return;
    let alive = true;
    let timer: number | undefined;
    let active = false;
    const load = () =>
      api<T>(path)
        .then((d) => {
          if (!alive) return;
          setData(d);
          setError(null);
          active = keep.current(d);
          if (active) timer = window.setTimeout(load, intervalMs);
        })
        .catch((e: Error) => {
          if (!alive) return;
          setError(e.message);
          if (active) timer = window.setTimeout(load, intervalMs * 2);
        });
    load();
    return () => { alive = false; window.clearTimeout(timer); };
  }, [path, intervalMs, tick]);

  const reload = useCallback(() => setTick((t) => t + 1), []);
  return { data, error, reload };
}
