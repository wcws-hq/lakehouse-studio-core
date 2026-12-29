// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useCallback, useMemo, useSyncExternalStore } from "react";

const listeners = new Set<() => void>();

function subscribe(cb: () => void) {
  listeners.add(cb);
  window.addEventListener("storage", cb);
  return () => { listeners.delete(cb); window.removeEventListener("storage", cb); };
}

function read(key: string): string | null {
  try { return window.localStorage.getItem(key); } catch { return null; }
}

/** JSON value kept in localStorage. `null` means nothing is stored; setting `null` removes the entry. All hooks on the same key stay in sync. */
export function useStored<T>(key: string): readonly [T | null, (next: T | null) => void] {
  const raw = useSyncExternalStore(subscribe, () => read(key), () => null);
  const value = useMemo(() => { try { return raw ? (JSON.parse(raw) as T) : null; } catch { return null; } }, [raw]);
  const set = useCallback((next: T | null) => {
    try {
      if (next === null) window.localStorage.removeItem(key); else window.localStorage.setItem(key, JSON.stringify(next));
    } catch { /* storage unavailable: the choice is not kept */ }
    listeners.forEach((l) => l());
  }, [key]);
  return [value, set] as const;
}

const RECENT_KEY = "ml.experiments.recent";

/** Remember that an experiment was opened, newest first, at most 50. */
export function recordExperimentVisit(id: string) {
  const ids = (() => { try { return JSON.parse(read(RECENT_KEY) ?? "[]") as string[]; } catch { return []; } })();
  try { window.localStorage.setItem(RECENT_KEY, JSON.stringify([id, ...ids.filter((x) => x !== id)].slice(0, 50))); } catch { /* not kept */ }
  listeners.forEach((l) => l());
}

export function useRecentExperiments(): string[] {
  const [ids] = useStored<string[]>(RECENT_KEY);
  return ids ?? [];
}
