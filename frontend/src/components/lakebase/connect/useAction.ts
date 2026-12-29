// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useCallback, useRef, useState } from "react";

/** Runs one request at a time: a second click while one is running does nothing. `busy` is the key of the running action, for the button's loading state.
 * The `api()` helper has already shown a failure as a toast; `run` answers whether the action worked. */
export function useAction() {
  const [busy, setBusy] = useState<string | null>(null);
  const inflight = useRef(false);
  const run = useCallback(async (key: string, action: () => Promise<unknown>): Promise<boolean> => {
    if (inflight.current) return false;
    inflight.current = true;
    setBusy(key);
    try {
      await action();
      return true;
    } catch {
      return false;
    } finally {
      inflight.current = false;
      setBusy(null);
    }
  }, []);
  return { busy, run };
}
