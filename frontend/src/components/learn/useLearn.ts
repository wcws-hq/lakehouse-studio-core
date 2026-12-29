// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useCallback, useEffect, useState } from "react";
import { ApiError, api } from "@/app/lib";
import { errorMessage } from "@/components/workspace/ui";

/**
 * Fetches a Learn endpoint. `data` is only returned for the current path, so navigating never shows the previous page's content.
 * `error` is the server's message; `notFound` is true when the server answered 404 (an unknown course or lesson).
 */
export function useLearn<T>(path: string) {
  const [loaded, setLoaded] = useState<{ path: string; data: T } | null>(null);
  const [failed, setFailed] = useState<{ path: string; message: string; notFound: boolean } | null>(null);
  const [tick, setTick] = useState(0);

  useEffect(() => {
    let live = true;
    api<T>(path)
      .then((data) => { if (live) setLoaded({ path, data }); })
      .catch((e) => { if (live) setFailed({ path, message: errorMessage(e), notFound: e instanceof ApiError && e.status === 404 }); });
    return () => { live = false; };
  }, [path, tick]);

  const reload = useCallback(() => setTick((t) => t + 1), []);
  const data = loaded && loaded.path === path ? loaded.data : null;
  const failure = failed && failed.path === path ? failed : null;
  return { data, error: data ? null : failure?.message ?? null, notFound: !data && !!failure?.notFound, reload };
}
