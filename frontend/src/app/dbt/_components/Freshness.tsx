// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { Database, RefreshCw } from "lucide-react";
import { api } from "@/app/lib";
import { Button, EmptyState, IconTile, Table, toast } from "@/components/shell";
import { StatusBadge, fmtDuration, fmtTime, useFetch } from "@/components/jobs/ui";
import { RUN_DENIED, type DbtRun, type NodeResult, type Period } from "./types";

type Row = {
  unique_id: string;
  source_name: string;
  name: string;
  relation_name: string | null;
  loaded_at_field: string | null;
  criteria: { warn_after?: Period | null; error_after?: Period | null } | null;
  result: NodeResult | null;
};
type Payload = { run_id: number | null; checked_at: number | null; sources: Row[] };

const period = (p?: Period | null) => (p && p.count ? `${p.count} ${p.period}${p.count === 1 ? "" : "s"}` : "not set");

export default function Freshness({ canRun, onOpenRun }: { canRun: boolean; onOpenRun: (id: number) => void }) {
  const { data, error, reload } = useFetch<Payload>("/api/dbt/freshness");
  const [busy, setBusy] = useState(false);

  async function check() {
    setBusy(true);
    try {
      let run = await api<DbtRun>("/api/dbt/runs", { method: "POST", body: JSON.stringify({ command: "source freshness" }) });
      toast.success("dbt source freshness started");
      while (run.status === "pending" || run.status === "running") {
        const { promise, resolve } = Promise.withResolvers<void>();
        setTimeout(resolve, 600);
        await promise;
        run = await api<DbtRun>(`/api/dbt/runs/${run.id}`);
      }
      reload();
      if (run.status === "success") toast.success("Source freshness checked");
      else toast.warning(`Source freshness finished with status ${run.status}`, { description: `Open run #${run.id} for the details.` });
    } catch (e) {
      toast.error(e);
    } finally {
      setBusy(false);
    }
  }

  if (error) return <div role="alert" className="m-4 rounded-lg border border-[var(--err)] bg-[var(--err-bg)] px-3 py-2">{error}</div>;

  return (
    <div className="h-full overflow-auto p-4">
      <div className="mb-4 flex flex-wrap items-center gap-3">
        <IconTile icon={<Database />} hue="amber" size="md" />
        <div className="min-w-0">
          <h2 className="text-[16px] font-semibold leading-6">Source freshness</h2>
          <p className="text-[var(--muted)]">
            {!data ? "Reading the project sources" : data.checked_at ? <>Last checked {fmtTime(data.checked_at)} in <button type="button" className="text-[var(--link)] hover:underline" onClick={() => onOpenRun(data.run_id!)}>run #{data.run_id}</button></> : "Never checked"}
          </p>
        </div>
        <Button variant="primary" className="ml-auto" icon={<RefreshCw />} onClick={() => void check()} loading={busy} disabled={!canRun} title={canRun ? undefined : RUN_DENIED}>Check freshness</Button>
      </div>
      <Table rows={data?.sources ?? []} rowKey={(s) => s.unique_id} loading={!data} empty={<EmptyState art="data" compact title="No sources declared" description="Declare sources in a YAML file under models to track how fresh their data is." />} columns={[
        { key: "source", header: "Source", width: "14%", cell: (s) => <span className="mono">{s.source_name}.{s.name}</span> },
        { key: "rel", header: "Relation", width: "20%", cell: (s) => <span className="mono text-[var(--muted)]">{s.relation_name?.replaceAll('"', "")}</span> },
        { key: "field", header: "Loaded at field", width: "13%", cell: (s) => s.loaded_at_field ? <span className="mono">{s.loaded_at_field}</span> : <span className="text-[var(--muted)]">not set</span> },
        { key: "warn", header: "Warn after", width: "9%", cell: (s) => period(s.criteria?.warn_after) },
        { key: "err", header: "Error after", width: "9%", cell: (s) => period(s.criteria?.error_after) },
        { key: "latest", header: "Latest record", width: "14%", cell: (s) => (s.result?.max_loaded_at ? fmtTime(Date.parse(s.result.max_loaded_at)) : "-") },
        { key: "age", header: "Age", width: "7%", cell: (s) => (s.result?.age_seconds != null ? fmtDuration(s.result.age_seconds * 1000) : "-") },
        { key: "status", header: "Status", cell: (s) => (s.result ? <StatusBadge status={s.result.status} /> : <span className="text-[var(--muted)]">Not checked</span>) },
      ]} />
    </div>
  );
}
