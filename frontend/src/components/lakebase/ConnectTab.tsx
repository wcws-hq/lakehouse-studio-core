// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { Skeleton } from "@/components/shell";
import FetchNotice from "./FetchNotice";
import { useFetch } from "@/components/admin/ui";
import { useInstance } from "./context";
import ConnectionPanel from "./connect/ConnectionPanel";
import CredentialsPanel, { type CredentialQuery } from "./connect/CredentialsPanel";
import EndpointPanel from "./connect/EndpointPanel";
import SettingsPanel from "./connect/SettingsPanel";
import type { ConnectState, CredentialPage } from "./connect/types";

const POLL_STATE_MS = 5000;
const POLL_LIST_MS = 10000;
const PAGE_SIZE = 25;

/** Managed PostgreSQL > Connect: the connection endpoint, ready-made connection strings, issued credentials and, for administrators, pooling, certificates and network access. */
export default function ConnectTab() {
  const lb = useInstance();
  const [query, setQuery] = useState<CredentialQuery>({ page: 0, state: "", q: "" });
  const state = useFetch<ConnectState>(`/api/lakebase/${lb.ref}/connect`, POLL_STATE_MS);
  const params = new URLSearchParams({ page: String(query.page + 1), page_size: String(PAGE_SIZE), state: query.state, q: query.q });
  const list = useFetch<CredentialPage>(`/api/lakebase/${lb.ref}/connect/credentials?${params}`, POLL_LIST_MS);

  if (!state.data) return state.error ? <FetchNotice error={state.error} stale={false} what="the connection endpoint" onRetry={state.reload} /> : <div className="flex flex-col gap-4" aria-busy="true"><Skeleton className="h-[220px] w-full" /><Skeleton className="h-[280px] w-full" /></div>;
  const data = state.data;
  const refresh = () => { state.reload(); list.reload(); };

  return (
    <div className="flex flex-col gap-4">
      <FetchNotice error={state.error} stale what="the connection endpoint" onRetry={state.reload} />
      <EndpointPanel state={data} onChange={refresh} />
      <CredentialsPanel state={data} data={list.data} error={list.error} query={query} onQuery={setQuery} reload={refresh} />
      <ConnectionPanel state={data} credentials={list.data?.credentials ?? []} />
      {data.manager && <SettingsPanel state={data} onChange={refresh} />}
    </div>
  );
}
