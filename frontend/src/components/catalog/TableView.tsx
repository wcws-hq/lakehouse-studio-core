// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useRouter, useSearchParams } from "next/navigation";
import { useState } from "react";
import { api } from "@/app/lib";
import { toast } from "@/components/shell";
import { cat, enc, isSystemCatalog, pathFor, type Overview } from "./api";
import { useCatalog } from "./context";
import { DropDialog, RenameDialog } from "./DropDialog";
import { ActionsMenu, CreateButton, ObjectHeader, ShareMenu, SplitButton, TabBar, useTabParam } from "./kit";
import PermissionsPanel from "./PermissionsPanel";
import ConvertDialog from "./delta/ConvertDialog";
import DeltaTab from "./delta/DeltaTab";
import DetailsTab from "./table/DetailsTab";
import HistoryTab from "./table/HistoryTab";
import InsightsTab from "./table/InsightsTab";
import LineageTab from "./table/LineageTab";
import OverviewTab from "./table/OverviewTab";
import QualityTab from "./table/QualityTab";
import ContractBadge from "../quality/contracts/ContractBadge";
import ProfileTab from "../quality/profiling/ProfileTab";
import ResultsOrigin from "../docintel/ResultsOrigin";
import PoliciesTab from "./policies/PoliciesTab";
import SampleTab from "./table/SampleTab";
import { LoadFailed, Loading, useAsync, useSubmit } from "./ui";

const TABS = ["Overview", "Sample Data", "Details", "Permissions", "Policies", "History", "Lineage", "Insights", "Profile", "Quality"] as const;
type Tab = (typeof TABS)[number] | "Delta";
/** Delta tables get an extra tab with write, merge, maintenance and schema operations after Details. */
const tabsFor = (delta: boolean): readonly Tab[] => (delta ? [...TABS.slice(0, 3), "Delta", ...TABS.slice(3)] : TABS);
/** System tables (system.access.audit) are read-only and have no grants, policies, history or quality of their own. */
const SYSTEM_TABS: readonly Tab[] = ["Overview", "Sample Data", "Details", "Insights"];

export default function TableView({ catalog, schema, name }: { catalog: string; schema: string; name: string }) {
  const router = useRouter();
  const params = useSearchParams();
  const { refresh } = useCatalog();
  const [dialog, setDialog] = useState<"drop" | "rename" | "convert" | null>(null);
  const fqn = `${catalog}.${schema}.${name}`;
  /** A new dashboard whose first dataset reads this table, opened in the dashboard editor. */
  const { busy, submit: openInDashboard } = useSubmit(async () => {
    const d = await api<{ id: string }>("/api/dashboards", { method: "POST", body: JSON.stringify({ name: `${name} dashboard` }) });
    await api(`/api/dashboards/${d.id}/draft`, {
      method: "PUT",
      body: JSON.stringify({ draft: {
        version: 2, datasets: [{ id: "dataset-1", name, sql: `select * from "${catalog}"."${schema}"."${name}"`, catalog, schema, params: [] }],
        pages: [{ id: "page-1", name: "Page 1", widgets: [] }], global_filters: [], settings: { theme: "default", canvas_width: "fluid" },
      } }),
    });
    toast.success("Dashboard created");
    router.push(`/dashboards/${d.id}`);
  });
  const q = useAsync(() => cat<Overview>(`/table/${enc(catalog)}/${enc(schema)}/${enc(name)}`), fqn);
  const system = isSystemCatalog(catalog, q.data?.data_source);
  const tabs = system ? SYSTEM_TABS : tabsFor(q.data?.delta === true);
  const [tab, setTab] = useTabParam<Tab>(fqn, tabs, params.get("tab"));

  if (q.error) return <LoadFailed message={q.error} />;
  if (!q.data) return <Loading />;
  const ov = q.data;
  const label = ov.kind === "VIEW" ? "view" : "table";
  const query = `select * from "${catalog}"."${schema}"."${name}" limit 100`;

  return (
    <div>
      <ObjectHeader kind={ov.kind} name={ov.name} fqn={ov.fqn} parents={[catalog, schema]} favorite={ov.favorite}
        badge={<><ContractBadge fqn={ov.fqn} engine={ov.data_source} /><ResultsOrigin fqn={ov.fqn} /></>}
        tabs={<TabBar tabs={tabs} value={tab} onChange={setTab} />}
        actions={<>
          <ActionsMenu items={[
            ...(ov.data_source === "uc" || system ? [] : [{ label: "Rename", onSelect: () => setDialog("rename") }]),
            { label: "Refresh", onSelect: () => { q.reload(); refresh(); } },
            ...(ov.kind === "TABLE" && !ov.delta && ov.data_source === "duckdb" && !system ? [{ label: "Convert to Delta", onSelect: () => setDialog("convert") }] : []),
            ...(system ? [] : [{ label: "Delete", danger: true, onSelect: () => setDialog("drop") }]),
          ]} />
          <SplitButton label="Open in a dashboard" onClick={openInDashboard} busy={busy} items={[
            { label: "Open in a dashboard", onSelect: openInDashboard },
            { label: "Open in SQL editor", href: `/sql?query=${enc(query)}` },
            { label: "Open in Vyx", href: "/vyx?create=1" },
          ]} />
          {!system && <ShareMenu onPermissions={() => setTab("Permissions")} access={{ kind: "table", objectId: ov.fqn }} />}
          <CreateButton items={[
            { label: "Query", href: `/sql?query=${enc(query)}` },
            { label: "Dashboard", onSelect: openInDashboard },
            { label: "Vyx space", href: "/vyx?create=1" },
          ]} />
        </>} />
      {tab === "Overview" && <OverviewTab ov={ov} reload={() => { q.reload(); refresh(); }} goto={setTab} />}
      {tab === "Sample Data" && <SampleTab ov={ov} />}
      {tab === "Details" && <DetailsTab ov={ov} />}
      {tab === "Permissions" && <PermissionsPanel fqn={ov.fqn} />}
      {tab === "Delta" && ov.delta && <DeltaTab ov={ov} onChanged={() => { q.reload(); refresh(); }} />}
      {tab === "History" && <HistoryTab ov={ov} onChanged={() => { q.reload(); refresh(); }} />}
      {tab === "Lineage" && <LineageTab ov={ov} />}
      {tab === "Insights" && <InsightsTab ov={ov} />}
      {tab === "Profile" && <ProfileTab ov={ov} />}
      {tab === "Quality" && <QualityTab ov={ov} />}
      {tab === "Policies" && <PoliciesTab ov={ov} />}
      {dialog === "drop" && (
        <DropDialog title={`Delete ${label} ${ov.name}`} path={`/tables/${enc(catalog)}/${enc(schema)}/${enc(name)}`}
          message={`This permanently deletes ${ov.fqn}${ov.dbt ? ", which is managed by dbt and will be recreated the next time dbt builds it" : ""}.`}
          onClose={() => setDialog(null)} onDone={() => { setDialog(null); refresh(); router.push(pathFor(`${catalog}.${schema}`)); }} />
      )}
      {dialog === "convert" && (
        <ConvertDialog ov={ov} onClose={() => setDialog(null)} onDone={(fqn, replaced) => { setDialog(null); refresh(); if (replaced) q.reload(); else router.push(pathFor(fqn)); }} />
      )}
      {dialog === "rename" && (
        <RenameDialog fqn={fqn} kind={label} onClose={() => setDialog(null)} onDone={(n) => { setDialog(null); refresh(); router.replace(pathFor(n)); }} />
      )}
    </div>
  );
}
