// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { ArrowDownToLine, ArrowUpFromLine, Database, Radio } from "lucide-react";
import { useFetch } from "@/components/admin/ui";
import { Select } from "@/components/shell";
import Notice from "@/components/compute/Notice";
import { StatCard } from "@/components/compute/ui";
import { useInstance } from "./context";
import FetchNotice from "./FetchNotice";
import type { DatabaseList } from "./extensions/types";
import LoginPanel from "./replication/LoginPanel";
import PublicationsPanel from "./replication/PublicationsPanel";
import ServerPanel from "./replication/ServerPanel";
import SlotsPanel from "./replication/SlotsPanel";
import SubscriptionsPanel from "./replication/SubscriptionsPanel";
import type { PublicationList, ReplicationStatus, SlotList, SubscriptionList } from "./replication/types";

const STATUS_POLL_MS = 15000;
const SUBSCRIPTION_POLL_MS = 5000; // a first copy is watched while it runs

/** Logical replication: publish the changes of this instance, and migrate an external PostgreSQL in while keeping it in sync until cutover. */
export default function ReplicationTab() {
  const lb = useInstance();
  const [database, setDatabase] = useState<string | null>(null);
  const base = `/api/lakebase/${lb.ref}/replication`;
  const qs = database ? `?database=${encodeURIComponent(database)}` : "";
  const dbs = useFetch<DatabaseList>(`/api/lakebase/${lb.ref}/databases`);
  const status = useFetch<ReplicationStatus>(`${base}${qs}`, STATUS_POLL_MS);
  const effective = database ?? status.data?.database ?? null;
  const live = status.data?.available === true && effective != null;
  const pubs = useFetch<PublicationList>(live ? `${base}/publications${qs}` : null);
  const slots = useFetch<SlotList>(live ? `${base}/slots` : null, STATUS_POLL_MS);
  const subs = useFetch<SubscriptionList>(live ? `${base}/subscriptions${qs}` : null, SUBSCRIPTION_POLL_MS);
  const refresh = () => { status.reload(); pubs.reload(); slots.reload(); subs.reload(); lb.reload(); };

  // What is on screen for another database than the one chosen is not shown as if it belonged to this one.
  const pubList = pubs.data && pubs.data.database === effective ? pubs.data : null;
  const subList = subs.data && subs.data.database === effective ? subs.data : null;

  const down = lb.instance != null && lb.instance.status !== "ready";
  if (down) return <Notice tone="warn">{lb.instance?.label} is not running. Start it on the Overview tab to manage its replication.</Notice>;

  const st = status.data;
  const inactive = (slots.data?.items ?? []).filter((s) => !s.active).length;
  const copied = (subList?.items ?? []).filter((s) => s.state === "streaming").length;
  return (
    <div className="flex flex-col gap-4">
      <FetchNotice error={dbs.error} stale={dbs.data != null} what="the database list" onRetry={dbs.reload} />
      <div className="grid grid-cols-[repeat(auto-fit,minmax(200px,1fr))] gap-3">
        <StatCard icon={<ArrowUpFromLine />} hue="violet" label="Publishing" value={st?.available ? (st.ready_to_publish ? "On" : st.settings.publishing ? "Waiting for restart" : "Off") : "None"} hint={st?.wal_level ? `wal_level ${st.wal_level}` : undefined} />
        <StatCard icon={<ArrowDownToLine />} hue="cyan" label="Subscriptions" value={subList ? subList.items.length : "None"} hint={subList ? `${copied} streaming` : undefined} />
        <StatCard icon={<Radio />} hue="amber" label="Slots" value={slots.data ? slots.data.items.length : "None"} hint={slots.data ? `${inactive} without a reader` : undefined} />
      </div>
      <div className="flex flex-wrap items-center gap-3">
        <Select aria-label="Database" value={effective} onChange={setDatabase} placeholder="Database" className="min-w-[200px]" prefix={<Database size={14} className="text-[var(--muted)]" aria-hidden />}
          options={(dbs.data?.databases ?? (effective ? [{ name: effective }] : [])).map((d) => ({ value: d.name, label: d.name }))} />
        <span className="text-[12px] text-[var(--muted)]">Publications and subscriptions belong to one database. Slots and the login belong to the whole server.</span>
      </div>

      <h2 className="text-[15px] font-semibold">Publish changes out</h2>
      <ServerPanel status={st} error={status.error} onRetry={status.reload} onChanged={refresh} />
      {live && effective && (
        <>
          <PublicationsPanel key={`pub:${effective}`} database={effective} status={st} list={pubList} error={pubs.error} onRetry={pubs.reload} onChanged={refresh} />
          <LoginPanel key={`login:${effective}`} database={effective} status={st} onChanged={refresh} />
          <SlotsPanel list={slots.data} error={slots.error} onRetry={slots.reload} onChanged={refresh} />
        </>
      )}

      <h2 className="mt-2 text-[15px] font-semibold">Migrate in</h2>
      {live && effective
        ? <SubscriptionsPanel key={`sub:${effective}`} database={effective} available={live} list={subList} error={subs.error} onRetry={subs.reload} onChanged={refresh} />
        : <Notice tone="info">{st && !st.available ? st.detail : "Loading."}</Notice>}
    </div>
  );
}
