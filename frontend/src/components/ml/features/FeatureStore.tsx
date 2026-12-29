// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { Layers } from "lucide-react";
import { Badge, Page, PageHeader, Tabs } from "@/components/shell";
import { useFetch } from "../ui";
import { ErrText, Loading, TABS, useStore, type ServerStatus, type TabId } from "./shared";
import { FeatureViewsTab } from "./FeatureViews";
import { EntitiesTab } from "./Entities";
import { ServicesTab } from "./Services";
import { OnlineLookup } from "./OnlineLookup";
import { HistoricalRetrieval } from "./Historical";
import { ServerTab } from "./ServerTab";

const LABELS: Record<TabId, string> = {
  views: "Feature views", entities: "Entities", services: "Feature services", online: "Online lookup", historical: "Historical retrieval", server: "Server",
};

export function FeatureStore() {
  const router = useRouter();
  const param = useSearchParams().get("tab");
  const tab = TABS.find((t) => t === param) ?? "views";
  const status = useFetch<{ feast_version: string; repo: string; server: ServerStatus }>("/api/features/status", 5000);
  const store = useStore();
  const server = status.data?.server;
  const counts: Partial<Record<TabId, number>> = store.data ? { views: store.data.views.length, entities: store.data.entities.length, services: store.data.services.length } : {};

  return (
    <Page>
      <PageHeader title="Feature Store" icon={<Layers />} iconHue="emerald"
        description={status.data ? <>Feast {status.data.feast_version}, repository <span className="mono break-all text-[12px]">{status.data.repo}</span></> : "Define entities and feature views, materialize them online and look features up."}
        actions={server && (
          <Link href="/features?tab=server" title={server.running ? server.url : "Feast server is stopped"}>
            <Badge tone={server.running ? "ok" : "neutral"} dot className="h-8 px-3 text-[13px]">{server.running ? "Feast server running" : "Feast server stopped"}</Badge>
          </Link>
        )}
        tabs={<Tabs<TabId> value={tab} onChange={(t) => router.replace(`/features?tab=${t}`, { scroll: false })} tabs={TABS.map((id) => ({ value: id, label: LABELS[id], count: counts[id] }))} />} />
      {(status.error ?? store.error) && <div className="mb-4"><ErrText message={status.error ?? store.error} /></div>}
      {!store.data ? (store.error ? null : <Loading />) : (
        <>
          {tab === "views" && <FeatureViewsTab views={store.data.views} reload={() => { store.reload(); status.reload(); }} />}
          {tab === "entities" && <EntitiesTab entities={store.data.entities} reload={store.reload} />}
          {tab === "services" && <ServicesTab services={store.data.services} views={store.data.views} reload={store.reload} />}
          {tab === "online" && <OnlineLookup store={store.data} />}
          {tab === "historical" && <HistoricalRetrieval store={store.data} />}
          {tab === "server" && <ServerTab views={store.data.views} entities={store.data.entities} onChanged={store.reload} />}
        </>
      )}
    </Page>
  );
}
