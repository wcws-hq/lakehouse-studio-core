// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useSyncExternalStore } from "react";
import { api } from "@/app/lib";

/** What the workspace administrators allow, as answered by `GET /api/settings/whoami`. The server refuses the request either way; this only decides which buttons exist. */
export type Capabilities = { notebookExport: boolean; resultsDownload: boolean };

// Both are on until the answer says otherwise: that is the workspace default, and a download the server refuses says why.
const DEFAULT: Capabilities = { notebookExport: true, resultsDownload: true };
let current = DEFAULT;
let loading: Promise<void> | null = null;
let loaded = false;
const listeners = new Set<() => void>();

/** Asks the server (once at a time) and updates every mounted component. Called again after an administrator changes a toggle on the page. */
export function refreshCapabilities(): Promise<void> {
  loading ??= api<{ capabilities?: { notebook_export?: boolean; results_download?: boolean } }>("/api/settings/whoami", { quiet: true })
    .then((r) => {
      loaded = true;
      current = { notebookExport: r.capabilities?.notebook_export !== false, resultsDownload: r.capabilities?.results_download !== false };
      listeners.forEach((fn) => fn());
    })
    .catch(() => undefined)
    .finally(() => { loading = null; });
  return loading;
}

function subscribe(fn: () => void): () => void {
  listeners.add(fn);
  return () => { listeners.delete(fn); };
}

/** Whether notebook export and results download are on in this workspace. One request per page load, shared by every button. */
export function useCapabilities(): Capabilities {
  useEffect(() => { if (!loaded) void refreshCapabilities(); }, []);
  return useSyncExternalStore(subscribe, () => current, () => DEFAULT);
}
