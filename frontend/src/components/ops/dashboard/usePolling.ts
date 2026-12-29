// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useCallback, useEffect, useState } from "react";
import { api, ApiError } from "@/app/lib";

export type Polled<T> = {
  data: T | null;
  /** The last failure; kept next to `data` so a dropped poll does not blank the page. Cleared by the next success. */
  error: ApiError | null;
  /** When the last successful read finished (epoch ms). */
  updatedAt: number | null;
  /** False while the browser tab is hidden: polling is paused until it is shown again. */
  active: boolean;
  /** True while a read is on its way. */
  fetching: boolean;
  refresh: () => void;
  /** Shows a document the caller already holds, for example the answer of a save, instead of waiting for the next read. */
  mutate: (next: T) => void;
};

/** A read that has not answered after this long is given up on and counted as a failure, so a hung server shows as reconnecting instead of staying "live". */
const READ_TIMEOUT_MS = 30_000;

/**
 * Reads a GET endpoint now and then every `intervalMs` (0 reads once), but only while the browser tab is visible: polling stops
 * when the tab is hidden and resumes with an immediate read when it comes back. `refresh` reads again at once.
 */
export function usePolling<T>(path: string | null, intervalMs: number): Polled<T> {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const [updatedAt, setUpdatedAt] = useState<number | null>(null);
  const [active, setActive] = useState(true);
  const [fetching, setFetching] = useState(false);
  const [tick, setTick] = useState(0);

  useEffect(() => {
    if (!path) return;
    let alive = true;
    let timer: number | undefined;
    let inflight: AbortController | null = null;

    // A slow server must not starve the page: a tick that finds a read still running waits for it instead of cancelling it.
    const load = async () => {
      if (inflight) return;
      const mine = new AbortController();
      inflight = mine;
      let timedOut = false;
      const giveUp = window.setTimeout(() => { timedOut = true; mine.abort(); }, READ_TIMEOUT_MS);
      setFetching(true);
      try {
        const next = await api<T>(path, { signal: mine.signal });
        if (!alive) return;
        setData(next);
        setError(null);
        setUpdatedAt(Date.now());
      } catch (e) {
        if (!alive) return;
        if (e instanceof DOMException && e.name === "AbortError") {
          if (timedOut) setError(new ApiError("The server did not answer in time.", 0));
          return;
        }
        setError(e instanceof ApiError ? e : new ApiError((e as Error).message, 0));
      } finally {
        clearTimeout(giveUp);
        if (inflight === mine) {
          inflight = null;
          if (alive) setFetching(false);
        }
      }
    };
    const start = () => {
      void load();
      if (intervalMs > 0) timer = window.setInterval(() => void load(), intervalMs);
    };
    const stop = () => { clearInterval(timer); timer = undefined; inflight?.abort(); inflight = null; setFetching(false); };
    const onVisibility = () => {
      stop();
      setActive(!document.hidden);
      if (!document.hidden) start();
    };

    if (!document.hidden) start();
    document.addEventListener("visibilitychange", onVisibility);
    return () => {
      alive = false;
      stop();
      document.removeEventListener("visibilitychange", onVisibility);
    };
  }, [path, intervalMs, tick]);

  const refresh = useCallback(() => setTick((t) => t + 1), []);
  const mutate = useCallback((next: T) => {
    setData(next);
    setError(null);
    setUpdatedAt(Date.now());
  }, []);
  return { data, error, updatedAt, active, fetching, refresh, mutate };
}
