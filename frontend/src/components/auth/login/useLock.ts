// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useCallback, useEffect, useState } from "react";

/** A temporary lock after a 429: counts down `remaining` seconds, then reports `released` until the next lock. */
export function useLock(): { remaining: number; locked: boolean; released: boolean; lock: (seconds: number) => void; clear: () => void } {
  const [state, setState] = useState<{ until: number; remaining: number; released: boolean }>({ until: 0, remaining: 0, released: false });

  const lock = useCallback((seconds: number) => {
    setState({ until: Date.now() + seconds * 1000, remaining: seconds, released: false });
  }, []);
  const clear = useCallback(() => setState({ until: 0, remaining: 0, released: false }), []);

  const running = state.remaining > 0;
  useEffect(() => {
    if (!running) return;
    const timer = window.setInterval(() => {
      setState((s) => {
        const remaining = Math.max(0, Math.ceil((s.until - Date.now()) / 1000));
        return remaining === s.remaining ? s : { ...s, remaining, released: remaining === 0 };
      });
    }, 250);
    return () => window.clearInterval(timer);
  }, [running]);

  return { remaining: state.remaining, locked: running, released: state.released, lock, clear };
}

/** 83 -> "1:23". */
export function formatCountdown(seconds: number): string {
  return `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`;
}
