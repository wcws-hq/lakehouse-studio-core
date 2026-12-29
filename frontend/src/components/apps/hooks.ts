// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useCallback, useEffect, useState } from "react";
import { api } from "@/app/lib";
import { useHeldPermission } from "@/components/auth/session";
import { errorMessage } from "@/components/workspace/ui";

/** Why creating, starting, restarting, deploying and editing apps is off for a role without apps.create (the server answers 403 with the same permission name). Stopping, deleting and logs are not affected. */
export const BUILD_APPS_REASON = "Your role cannot create, start, restart, deploy or edit apps. That needs the apps.create permission: ask a workspace administrator to grant it.";

/** Whether the signed-in person holds apps.create; the apps pages disable every create, start, restart, deploy and source edit control by it. */
export function useCanBuildApps(): boolean {
  return useHeldPermission("apps.create");
}

/**
 * Fetch a JSON endpoint now, then again every `ms` milliseconds. Keeps the last good data when a refresh fails.
 * A tick is skipped while the previous request is still running, so a slow server is not buried under requests.
 */
export function usePolled<T>(path: string | null, ms: number) {
  const [state, setState] = useState<{ path: string | null; data: T | null; error: string | null }>({ path, data: null, error: null });
  const [tick, setTick] = useState(0);
  const reload = useCallback(() => setTick((n) => n + 1), []);

  useEffect(() => {
    if (!path) return;
    let cancelled = false;
    let running = false;
    const load = () => {
      if (running) return;
      running = true;
      api<T>(path)
        .then((d) => { if (!cancelled) setState({ path, data: d, error: null }); })
        .catch((e) => { if (!cancelled) setState((s) => ({ path, data: s.path === path ? s.data : null, error: errorMessage(e) })); })
        .finally(() => { running = false; });
    };
    load();
    const timer = setInterval(load, ms);
    return () => { cancelled = true; clearInterval(timer); };
  }, [path, ms, tick]);

  const current = state.path === path;
  return { data: current ? state.data : null, error: current ? state.error : null, reload };
}
