// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useCallback, useEffect, useState } from "react";
import { api } from "@/app/lib";
import type { SettingsValues, SettingsView } from "./types";

/**
 * The account settings the wizard edits. `save` sends only the changed keys and then re-reads the view, so the next step starts
 * from what the server really stored. Failures are thrown (not toasted) for the step to show next to its fields.
 */
export function useSettingsView(enabled: boolean) {
  const [view, setView] = useState<SettingsView | null>(null);
  const [error, setError] = useState<string | null>(null);

  const reload = useCallback(async () => {
    try {
      setView(await api<SettingsView>("/api/account/settings", { quiet: true }));
      setError(null);
    } catch (e) {
      setError((e as Error).message);
    }
  }, []);

  useEffect(() => {
    if (!enabled) return;
    // loads the settings once the owner exists; the state is set when the request settles
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void reload();
  }, [enabled, reload]);

  const save = useCallback(async (patch: Partial<SettingsValues>) => {
    await api("/api/account/settings", { method: "PUT", quiet: true, body: JSON.stringify(patch) });
    await reload();
  }, [reload]);

  return { view, error, reload, save };
}
