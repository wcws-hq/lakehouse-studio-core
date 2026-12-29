// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { CircleCheck, CircleX, Rocket } from "lucide-react";
import { useState } from "react";
import { api } from "@/app/lib";
import { Check, fmtTime } from "@/components/admin/ui";
import { Badge, Button, Field, Input, Select, Table, toast, type BadgeTone, type Column } from "@/components/shell";
import type { BootstrapComponent, BootstrapRun, Host, WorkerComponent } from "../types";
import BootstrapLog, { COMPONENT_LABEL } from "./BootstrapLog";
import { Card, Notice, mono, useAction } from "./shared";

type SparkMode = "local" | "standalone";

const RUN_TONE: Record<BootstrapRun["status"], BadgeTone> = { running: "info", success: "ok", failed: "err", cancelled: "neutral" };
const RUN_LABEL: Record<BootstrapRun["status"], string> = { running: "Running", success: "Succeeded", failed: "Failed", cancelled: "Cancelled" };
const SPARK_MODES = [{ value: "local" as const, label: "Local" }, { value: "standalone" as const, label: "Standalone" }];
const COMPONENTS: BootstrapComponent[] = ["duckdb", "postgres", "spark"];

function componentDetail(name: BootstrapComponent, c: WorkerComponent): string {
  const parts: string[] = [];
  if (c.port !== undefined) parts.push(`port ${c.port}`);
  if (c.database) parts.push(`database ${c.database}`);
  if (c.user) parts.push(`user ${c.user}`);
  if (c.engine) parts.push(`engine ${c.engine}`);
  if (name === "postgres" && c.port !== undefined) parts.push("loopback only");
  return parts.join(", ") || "-";
}

export default function WorkerCard({ host, runs, onChanged }: { host: Host; runs: BootstrapRun[]; onChanged: () => void }) {
  const [wanted, setWanted] = useState<Record<BootstrapComponent, boolean>>({ duckdb: true, postgres: false, spark: false });
  const [port, setPort] = useState("5432");
  const [sparkMode, setSparkMode] = useState<SparkMode>("local");
  const [picked, setPicked] = useState<number | null>(null);
  const start = useAction();
  const verify = useAction();

  const pinned = host.host_key !== null && (host.bastion === null || host.bastion_host_key !== null);
  const sorted = [...runs].sort((a, b) => b.id - a.id);
  const active = sorted.find((r) => r.status === "running");
  const viewing = picked ?? active?.id ?? sorted[0]?.id ?? null;
  const portNumber = Number(port);
  const portOk = Number.isInteger(portNumber) && portNumber >= 1 && portNumber <= 65535;
  const chosen = COMPONENTS.filter((c) => wanted[c]);
  const canRun = pinned && !active && chosen.length > 0 && (!wanted.postgres || portOk);
  const worker = host.worker;
  const installed = COMPONENTS.flatMap((c) => { const comp = worker?.components[c]; return comp?.installed ? [{ name: c, comp }] : []; });
  const verified = worker?.last_verified ?? null;
  const locked = !pinned || !!active;

  async function runSetup() {
    await start.run(async () => {
      const body = { components: chosen, postgres_port: wanted.postgres ? portNumber : undefined, spark_mode: wanted.spark ? sparkMode : undefined };
      const r = await api<{ run_id: number }>(`/api/remote/hosts/${host.id}/bootstrap`, { method: "POST", body: JSON.stringify(body) });
      setPicked(r.run_id);
      onChanged();
      toast.success("Worker setup started");
    });
  }

  const runColumns: Column<BootstrapRun>[] = [
    { key: "run", header: "Run", width: "70px", cell: (r) => <button type="button" className="text-[var(--link)] hover:underline" aria-label={`Show log of run ${r.id}`} onClick={() => setPicked(r.id)}>#{r.id}</button> },
    { key: "status", header: "Status", width: "120px", cell: (r) => <Badge tone={RUN_TONE[r.status]} dot>{RUN_LABEL[r.status]}</Badge> },
    { key: "components", header: "Components", cell: (r) => r.components.map((c) => COMPONENT_LABEL[c] ?? c).join(", ") },
    { key: "started", header: "Started", width: "180px", cell: (r) => fmtTime(r.started_at) },
    { key: "ended", header: "Ended", width: "180px", cell: (r) => fmtTime(r.ended_at) },
    { key: "by", header: "By", width: "110px", cell: (r) => r.actor },
  ];
  const installedColumns: Column<(typeof installed)[number]>[] = [
    { key: "component", header: "Component", width: "160px", cell: (i) => COMPONENT_LABEL[i.name] },
    { key: "version", header: "Version", width: "130px", cell: (i) => i.comp.version ?? "-" },
    { key: "details", header: "Details", cell: (i) => componentDetail(i.name, i.comp) },
    { key: "path", header: "Path", cell: (i) => <span className={mono}>{i.comp.path ?? "-"}</span> },
  ];

  return (
    <Card title="Set up as Lakehouse worker" icon={<Rocket />} hue="blue">
      <p className="text-[var(--muted)]">Installs the selected components under ~/.lakehouse on this host over SSH, so engines, SQL, jobs and dbt can run there. Running setup again is safe.</p>
      {!pinned && <Notice tone="warn" title="Pin the host key first">Setup connects over SSH and is disabled until the host key{host.bastion ? " and the bastion key are" : " is"} pinned. Use the Host key card above.</Notice>}

      <fieldset className="space-y-3">
        <legend className="sr-only">Components to install</legend>
        <Check checked={wanted.duckdb} onChange={(v) => setWanted({ ...wanted, duckdb: v })} disabled={locked}>DuckDB + dbt worker</Check>
        <div className="flex flex-wrap items-center gap-4">
          <Check checked={wanted.postgres} onChange={(v) => setWanted({ ...wanted, postgres: v })} disabled={locked}>PostgreSQL (loopback only)</Check>
          {wanted.postgres && (
            <Field label="Port" error={portOk ? undefined : "Enter a port from 1 to 65535."}>
              <Input aria-label="PostgreSQL port" wrapperClassName="w-28" inputMode="numeric" invalid={!portOk} value={port} onChange={(e) => setPort(e.target.value)} disabled={locked} />
            </Field>
          )}
        </div>
        <div className="flex flex-wrap items-center gap-4">
          <Check checked={wanted.spark} onChange={(v) => setWanted({ ...wanted, spark: v })} disabled={locked}>Spark (optional)</Check>
          {wanted.spark && (
            <div className="flex items-center gap-2">
              <span>Mode</span>
              <Select aria-label="Spark mode" value={sparkMode} onChange={setSparkMode} options={SPARK_MODES} disabled={locked} />
            </div>
          )}
        </div>
        {wanted.postgres && <p className="text-xs text-[var(--muted)]">PostgreSQL listens on 127.0.0.1 only and is reached through an SSH tunnel.</p>}
        {wanted.spark && <p className="text-xs text-[var(--muted)]">Spark is optional and not needed for SQL, dbt or jobs.</p>}
      </fieldset>
      <div className="flex items-center gap-3">
        <Button variant="primary" loading={start.busy} disabled={!canRun} onClick={runSetup}>{start.busy ? "Starting" : "Run setup"}</Button>
        {active && <span className="text-[var(--muted)]">Run #{active.id} is in progress.</span>}
        {pinned && !active && chosen.length === 0 && <span className="text-[var(--muted)]">Select at least one component.</span>}
      </div>

      {viewing !== null && (
        <div className="space-y-2 pt-2">
          <h3 className="font-semibold">Setup log</h3>
          <BootstrapLog key={viewing} hostId={host.id} runId={viewing} onSettled={onChanged} />
        </div>
      )}

      {sorted.length > 0 && (
        <div className="space-y-2 pt-2">
          <h3 className="font-semibold">Run history</h3>
          <div className="rounded-lg border border-[var(--line)]">
            <Table columns={runColumns} rows={sorted} rowKey={(r) => String(r.id)} selectedKey={viewing === null ? null : String(viewing)} />
          </div>
        </div>
      )}

      <div className="space-y-2 pt-2">
        <h3 className="font-semibold">Installed components</h3>
        {installed.length === 0 ? <p className="text-[var(--muted)]">Nothing is installed on this host yet.</p> : (
          <div className="rounded-lg border border-[var(--line)]">
            <Table columns={installedColumns} rows={installed} rowKey={(i) => i.name} />
          </div>
        )}
        {worker?.bootstrapped_at && <p className="text-xs text-[var(--muted)]">Last set up {fmtTime(worker.bootstrapped_at)}.</p>}
      </div>

      <div className="space-y-2 pt-2">
        <div className="flex items-center gap-3">
          <h3 className="font-semibold">Verification</h3>
          {verified && <Badge tone={verified.ok ? "ok" : "err"} dot>{verified.ok ? "All checks passed" : "Checks failed"}</Badge>}
          <Button className="ml-auto" loading={verify.busy} disabled={!pinned || !worker}
            onClick={() => void verify.run(async () => { await api(`/api/remote/hosts/${host.id}/verify`, { method: "POST" }); onChanged(); })}>
            {verify.busy ? "Verifying" : "Verify again"}
          </Button>
        </div>
        {verified ? (
          <>
            <ul className="space-y-1.5">
              {verified.checks.map((c) => (
                <li key={c.name} className="flex items-start gap-2">
                  {c.ok ? <CircleCheck size={16} role="img" aria-label="Passed" className="mt-0.5 shrink-0 text-[var(--ok)]" /> : <CircleX size={16} role="img" aria-label="Failed" className="mt-0.5 shrink-0 text-[var(--err)]" />}
                  <div className="min-w-0"><span className="font-medium">{c.name}</span>{c.detail && <span className="mono ml-2 break-words text-[13px] text-[var(--muted)]">{c.detail}</span>}</div>
                </li>
              ))}
            </ul>
            <p className="text-xs text-[var(--muted)]">Verified {fmtTime(verified.at)}.</p>
          </>
        ) : <p className="text-[var(--muted)]">{worker ? "This worker has not been verified yet." : "Verification runs after the worker is set up."}</p>}
      </div>
    </Card>
  );
}
