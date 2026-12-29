// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { api } from "@/app/lib";
import { datasetListing, installedKey, publisherEntry, shareProviderEntry, sharedListing, type Listing, type ProviderEntry } from "./catalog";
import { API_BASE, useLoad } from "./shared";
import type { Installed, OpenDataset, Provider, Publisher, SharedTable } from "./types";

type TablesState = { items: SharedTable[] } | { error: string };

type Data = {
  listings: Listing[];
  providers: ProviderEntry[];
  /** Connected Delta Sharing providers as stored by the server. */
  connected: Provider[] | null;
  installed: Installed[] | null;
  installedError: string | null;
  /** Install rows by listing key. */
  installedByKey: Map<string, Installed[]>;
  /** True until datasets, providers and every provider's table list have answered. */
  loading: boolean;
  /** Load errors that affect what is shown, one line each. */
  errors: string[];
  /** Table list failure for one connected provider, if any. */
  providerError: (id: string) => string | null;
  /** Call after a provider was connected so it is listed at once, before the server list is fetched again. */
  providerAdded: (p: Provider) => void;
  /** Call after a provider was removed. */
  providerRemoved: () => void;
  reloadInstalled: () => void;
  reloadTables: (providerId: string) => void;
  /** Fetch again everything that failed to load (datasets, providers, installs, a provider's tables). */
  retry: () => void;
};

const Ctx = createContext<Data | null>(null);

export function useMarketplace(): Data {
  const v = useContext(Ctx);
  if (!v) throw new Error("useMarketplace must be used inside MarketplaceData");
  return v;
}

export default function MarketplaceData({ children }: { children: ReactNode }) {
  const datasets = useLoad<{ items: OpenDataset[]; publishers: Publisher[] }>(`${API_BASE}/datasets`);
  const providers = useLoad<{ items: Provider[] }>(`${API_BASE}/providers`);
  const installed = useLoad<{ items: Installed[] }>(`${API_BASE}/installed`);
  const [added, setAdded] = useState<Provider[]>([]);
  const [tables, setTables] = useState<Record<string, TablesState>>({});
  const requested = useRef(new Set<string>());

  const fetchTables = useCallback((id: string) => {
    requested.current.add(id);
    api<{ items: SharedTable[] }>(`${API_BASE}/providers/${id}/tables`)
      .then((r) => setTables((t) => ({ ...t, [id]: { items: r.items } })))
      .catch((e: Error) => setTables((t) => ({ ...t, [id]: { error: e.message } })));
  }, []);

  const serverList = providers.data?.items ?? null;
  const connected = useMemo(() => serverList && [...serverList, ...added.filter((a) => !serverList.some((p) => p.id === a.id))], [serverList, added]);
  useEffect(() => {
    for (const p of connected ?? []) if (!requested.current.has(p.id)) fetchTables(p.id);
  }, [connected, fetchTables]);

  const reloadTables = useCallback((id: string) => {
    setTables((t) => { const next = { ...t }; delete next[id]; return next; });
    fetchTables(id);
  }, [fetchTables]);

  const value = useMemo<Data>(() => {
    const pubs = datasets.data?.publishers ?? [];
    const pubById = new Map(pubs.map((p) => [p.id, p]));
    const listings: Listing[] = (datasets.data?.items ?? []).map((d) => datasetListing(d, pubById.get(d.publisher)));
    const errors: string[] = [];
    if (datasets.error) errors.push(`Open datasets could not be loaded. ${datasets.error}`);
    if (providers.error) errors.push(`Providers could not be loaded. ${providers.error}`);
    let pending = !datasets.data && !datasets.error;
    if (!providers.data && !providers.error) pending = true;
    for (const p of connected ?? []) {
      const t = tables[p.id];
      if (!t) pending = true;
      else if ("items" in t) for (const row of t.items) listings.push(sharedListing(p, row));
      else errors.push(`Tables from ${p.name} could not be listed. ${t.error}`);
    }
    const entries = [...(connected ?? []).map(shareProviderEntry), ...pubs.map(publisherEntry)];
    const installedByKey = new Map<string, Installed[]>();
    for (const i of installed.data?.items ?? []) {
      const k = installedKey(i);
      installedByKey.set(k, [...(installedByKey.get(k) ?? []), i]);
    }
    return {
      listings, providers: entries, connected, installed: installed.data?.items ?? null, installedError: installed.error, installedByKey,
      loading: pending, errors,
      providerError: (id) => { const t = tables[id]; return t && "error" in t ? t.error : null; },
      providerAdded: (p) => { setAdded((a) => [...a, p]); providers.reload(); }, providerRemoved: () => { setAdded([]); providers.reload(); }, reloadInstalled: () => installed.reload(), reloadTables,
      retry: () => {
        if (datasets.error) datasets.reload();
        if (providers.error) providers.reload();
        if (installed.error) installed.reload();
        for (const [id, t] of Object.entries(tables)) if ("error" in t) reloadTables(id);
      },
    };
  }, [datasets, providers, connected, installed, tables, reloadTables]);

  return <Ctx.Provider value={value}>{children}</Ctx.Provider>;
}
