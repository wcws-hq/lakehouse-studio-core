// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { useFetch } from "@/components/admin/ui";
import { Skeleton } from "@/components/shell";
import { useInstance } from "./context";
import FetchNotice from "./FetchNotice";
import ObjectsPanel from "./dataapi/ObjectsPanel";
import SettingsPanel from "./dataapi/SettingsPanel";
import Snippets from "./dataapi/Snippets";
import StatePanel from "./dataapi/StatePanel";
import type { DataApiStatus, RolesInfo } from "./dataapi/types";

const POLL_MS = 5000;

/** The Data API of one instance: PostgREST's state, what it serves, which tables are on, row-level security and how to call it. */
export default function DataApiTab() {
  const lb = useInstance();
  const status = useFetch<DataApiStatus>(`/api/lakebase/${lb.ref}/data-api`, POLL_MS);
  const roles = useFetch<RolesInfo>(`/api/lakebase/${lb.ref}/data-api/roles`);
  const [example, setExample] = useState<string | null>(null);

  if (!status.data) {
    return status.error
      ? <FetchNotice error={status.error} stale={false} what="the Data API" onRetry={status.reload} />
      : <div role="status" aria-label="Loading" className="flex flex-col gap-4"><Skeleton className="h-56 w-full" /><Skeleton className="h-40 w-full" /></div>;
  }
  const s = status.data;
  const running = s.enabled && s.state !== "disabled";
  return (
    <div className="flex flex-col gap-4">
      <FetchNotice error={status.error} stale what="the Data API status" onRetry={status.reload} />
      <StatePanel lbRef={lb.ref} status={s} instanceRunning={lb.instance?.status === "ready"} onChange={() => { status.reload(); roles.reload(); lb.reload(); }} />
      {running && (
        <>
          <SettingsPanel lbRef={lb.ref} status={s} onSaved={status.reload} />
          {roles.error ? <FetchNotice error={roles.error} stale={false} what="the database roles" onRetry={roles.reload} /> : (
            <ObjectsPanel lbRef={lb.ref} status={s} roles={roles.data?.roles ?? []} onExample={setExample} onChanged={status.reload} />
          )}
          <Snippets status={s} example={example} />
        </>
      )}
    </div>
  );
}
