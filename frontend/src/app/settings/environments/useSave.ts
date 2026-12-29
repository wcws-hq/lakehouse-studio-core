// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useCallback, useRef, useState } from "react";
import { toast } from "@/components/shell";

/** Tracks one save action: a busy flag, `message` as a success toast and the failure as an error toast. A second call while one is running is ignored, so a double click cannot save twice. */
export function useSave() {
  const [busy, setBusy] = useState(false);
  const running = useRef(false);
  const run = useCallback(async (action: () => Promise<void>, message?: string): Promise<void> => {
    if (running.current) return;
    running.current = true;
    setBusy(true);
    try {
      await action();
      if (message) toast.success(message);
    } catch (e) {
      toast.error(e);
    } finally {
      running.current = false;
      setBusy(false);
    }
  }, []);
  return { busy, run };
}
