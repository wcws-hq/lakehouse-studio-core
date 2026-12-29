// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { useCallback, useSyncExternalStore } from "react";

const listeners = new Set<() => void>();
const emit = () => listeners.forEach((l) => l());

/** State kept in localStorage (JSON). Server render and first client render use the fallback. */
export function usePersisted<T>(key: string, fallback: T): [T, (v: T) => void] {
  const subscribe = useCallback((cb: () => void) => {
    listeners.add(cb);
    window.addEventListener("storage", cb);
    return () => { listeners.delete(cb); window.removeEventListener("storage", cb); };
  }, []);
  const raw = useSyncExternalStore(subscribe, () => localStorage.getItem(key), () => null);
  let value = fallback;
  if (raw !== null) {
    try { value = JSON.parse(raw) as T; } catch { value = fallback; }
  }
  const set = useCallback((v: T) => { localStorage.setItem(key, JSON.stringify(v)); emit(); }, [key]);
  return [value, set];
}
