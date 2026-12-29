// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { useRef, useState, type ReactNode } from "react";
import { api } from "@/app/lib";
import { Button, Dialog, Field, Input, Select, TextArea, toast, type SelectOption } from "@/components/shell";
import { isCloud } from "./format";
import { formFrom, toConfig, type Form } from "./poolForm";
import type { ConnectionRef, Meta, Pool, PoolKind } from "./types";
import { errText } from "./useLoad";

function Section({ title, hint, children }: { title: string; hint?: ReactNode; children: ReactNode }) {
  return (
    <section className="flex flex-col gap-3 border-t border-[var(--divider)] pt-4">
      <div>
        <h3 className="text-[13px] font-semibold">{title}</h3>
        {hint && <p className="text-[12px] text-[var(--muted)]">{hint}</p>}
      </div>
      {children}
    </section>
  );
}

const Row = ({ children }: { children: ReactNode }) => <div className="grid grid-cols-2 gap-3">{children}</div>;

/** Create (no `pool`) or edit a serverless pool. Calls onSaved with the stored pool. */
export default function PoolDialog({ meta, pool, onSaved, onClose }: { meta: Meta; pool?: Pool; onSaved: (p: Pool) => void; onClose: () => void }) {
  const editing = !!pool;
  const [name, setName] = useState(pool?.name ?? "");
  const [kind, setKind] = useState<PoolKind>(pool?.kind ?? "local");
  const [connection, setConnection] = useState<string>(pool?.connection_id ?? "");
  const [f, setF] = useState<Form>(formFrom(pool?.config ?? meta.defaults));
  const [busy, setBusy] = useState(false);
  const inflight = useRef(false);
  const [error, setError] = useState<{ field: string | null; message: string } | null>(null);
  const set = <K extends keyof Form>(k: K, v: Form[K]) => setF((x) => ({ ...x, [k]: v }));
  const bad = (k: string) => error?.field === k;
  const err = (k: string) => (bad(k) ? error?.message : undefined);

  const info = meta.kinds.find((k) => k.kind === kind);
  const provider = info?.provider;
  const connections: ConnectionRef[] = provider ? meta.connections[provider] ?? [] : [];
  const cloud = isCloud(kind);
  const local = kind === "local";
  const spotForced = cloud && f.spot;

  const kindOptions: SelectOption<PoolKind>[] = meta.kinds.map((k) => {
    const noConn = k.needs_connection && (meta.connections[k.provider ?? ""] ?? []).length === 0;
    const noSky = isCloud(k.kind) && !meta.skypilot.installed;
    const reason = noSky ? "SkyPilot is not installed on the server" : noConn ? `Add ${k.kind === "host" || /^[AEIOU]/.test(k.label) ? "an" : "a"} ${k.label} connection under Cloud connections first` : undefined;
    return { value: k.kind, label: k.label, disabled: editing ? k.kind !== pool.kind : !!reason, description: reason };
  });
  const connectionOptions: SelectOption[] = connections.map((c) => ({ value: c.id, label: c.name, description: c.status }));
  if (pool?.connection_id && !connections.some((c) => c.id === pool.connection_id)) {
    connectionOptions.unshift({ value: pool.connection_id, label: pool.connection_name ?? pool.connection_id, description: pool.connection_missing ? "This connection no longer exists" : undefined });
  }

  const chooseKind = (k: PoolKind) => {
    setKind(k);
    const p = meta.kinds.find((x) => x.kind === k)?.provider;
    setConnection(p ? meta.connections[p]?.[0]?.id ?? "" : "");
    setError(null);
  };

  const submit = async () => {
    if (inflight.current) return;
    const built = toConfig(f, kind);
    if ("field" in built) { setError({ field: built.field, message: built.message }); return; }
    if (info?.needs_connection && !connection) { setError({ field: "connection", message: "Choose a connection." }); return; }
    inflight.current = true;
    setBusy(true);
    setError(null);
    try {
      const body = { name: name.trim(), connection_id: info?.needs_connection ? connection : null, config: built.config };
      const saved = editing
        ? await api<Pool>(`/api/serverless/pools/${pool.id}`, { method: "PUT", quiet: true, body: JSON.stringify({ name: body.name, connection_id: body.connection_id, config: body.config }) })
        : await api<Pool>("/api/serverless/pools", { method: "POST", quiet: true, body: JSON.stringify({ ...body, kind }) });
      toast.success(editing ? "Pool saved" : "Pool created", { description: saved.name });
      onSaved(saved);
    } catch (e) {
      const message = errText(e);
      const field = ["name", "idle_minutes", "max_workers", "disk_gb", "max_daily_spend", "hourly_cost", "cpus", "memory", "accelerators", "instance_type", "image", "region", "python", "packages", "setup"]
        .find((k) => message.startsWith(k) || message.startsWith(`'${k}`)) ?? (message.startsWith("'") ? "packages" : null);
      setError({ field, message });
      inflight.current = false;
      setBusy(false);
    }
  };
  return (
    <Dialog title={editing ? `Edit ${pool.name}` : "Create serverless pool"} width={680} onClose={onClose} dismissOnBackdrop={false}
      description={editing ? "Changes affect clusters on their next start." : "A pool starts workers when work arrives and scales to zero when idle."}
      footer={<>
        <div role="alert" className="mr-auto min-w-0 flex-1 self-center text-[var(--err)]">{error && (error.field === null || error.field === "name") ? error.message : ""}</div>
        <Button onClick={onClose} disabled={busy}>Cancel</Button>
        <Button variant="primary" loading={busy} onClick={submit}>{editing ? "Save" : "Create pool"}</Button>
      </>}>
      <div className="flex flex-col gap-4">
        <Row>
          <Field label="Name" required hint="Letters, digits, dot, underscore or dash. Used as the engine name serverless:<name>.">
            <Input value={name} onChange={(e) => setName(e.target.value)} invalid={bad("name")} placeholder="analytics-pool" />
          </Field>
          <Field label="Type" required hint={editing ? "The type cannot change after creation." : info?.note}>
            <Select value={kind} onChange={chooseKind} options={kindOptions} disabled={editing} aria-label="Pool type" className="w-full" />
          </Field>
        </Row>
        {!editing && meta.kinds.some((k) => k.needs_connection && (meta.connections[k.provider ?? ""] ?? []).length === 0) && (
          <p className="-mt-2 text-[12px] text-[var(--muted)]">Types without a connection are disabled. <Link href="/compute/clouds" className="text-[var(--link)] hover:underline">Open Cloud connections</Link> to add one.</p>
        )}
        {info?.needs_connection && (
          <Field label={kind === "host" ? "SSH host connection" : `${info.label} connection`} required error={err("connection")}>
            <Select value={connection} onChange={setConnection} options={connectionOptions} placeholder="Choose a connection" invalid={bad("connection")} aria-label="Connection" className="w-full" />
          </Field>
        )}

        {cloud && (
          <Section title="Compute" hint="Leave a field empty to let SkyPilot choose. CPUs and memory accept a minimum such as 4+.">
            <Row>
              <Field label="Region" error={err("region")}><Input value={f.region} onChange={(e) => set("region", e.target.value)} invalid={bad("region")} placeholder="us-east-1" /></Field>
              <Field label="Instance type" error={err("instance_type")}><Input value={f.instance_type} onChange={(e) => set("instance_type", e.target.value)} invalid={bad("instance_type")} placeholder="m6i.xlarge" /></Field>
              <Field label="CPUs" error={err("cpus")}><Input value={f.cpus} onChange={(e) => set("cpus", e.target.value)} invalid={bad("cpus")} placeholder="4+" /></Field>
              <Field label="Memory (GB)" error={err("memory")}><Input value={f.memory} onChange={(e) => set("memory", e.target.value)} invalid={bad("memory")} placeholder="16+" /></Field>
              <Field label="Accelerators" error={err("accelerators")}><Input value={f.accelerators} onChange={(e) => set("accelerators", e.target.value)} invalid={bad("accelerators")} placeholder="T4:1" /></Field>
              <Field label="Disk (GB)" error={err("disk_gb")}><Input type="number" min={10} value={f.disk_gb} onChange={(e) => set("disk_gb", e.target.value)} invalid={bad("disk_gb")} /></Field>
            </Row>
            <Field label="Image" error={err("image")}><Input value={f.image} onChange={(e) => set("image", e.target.value)} invalid={bad("image")} placeholder="Image id, empty for the provider default" /></Field>
            {kind !== "digitalocean" && (
              <label className="flex items-center gap-2">
                <input type="checkbox" checked={f.spot} onChange={(e) => set("spot", e.target.checked)} className="size-4 accent-[var(--accent)]" />
                <span>Use spot instances (cheaper, can be reclaimed by the provider; clusters are deleted when idle)</span>
              </label>
            )}
          </Section>
        )}
        {local && (
          <Section title="Compute" hint="A local worker runs on this machine, so no instance is chosen.">
            <Field label="Hourly cost (USD)" hint="Counted per hour a worker is up, for budgeting only." error={err("hourly_cost")}>
              <Input type="number" min={0} step={0.01} value={f.hourly_cost} onChange={(e) => set("hourly_cost", e.target.value)} invalid={bad("hourly_cost")} placeholder="0.00" />
            </Field>
          </Section>
        )}

        <Section title="Scaling">
          <Row>
            <Field label="Idle time before scaling down" error={err("idle_minutes")} hint={local ? "Local pools accept decimals from 0.1." : "Whole minutes, at least 1."}>
              <Input type="number" min={local ? 0.1 : 1} step={local ? 0.1 : 1} value={f.idle_minutes} onChange={(e) => set("idle_minutes", e.target.value)} invalid={bad("idle_minutes")} trailing="minutes" />
            </Field>
            <Field label="Max workers" error={err("max_workers")} hint={kind === "host" ? "An SSH host runs one worker." : "Between 1 and 8."}>
              <Input type="number" min={1} max={8} value={kind === "host" ? "1" : f.max_workers} disabled={kind === "host"} onChange={(e) => set("max_workers", e.target.value)} invalid={bad("max_workers")} />
            </Field>
          </Row>
          <Field label="When idle" hint={spotForced ? "Spot instances cannot be stopped, so they are always deleted." : undefined}>
            <Select value={spotForced ? "down" : f.idle_action} onChange={(v) => set("idle_action", v)} disabled={spotForced} aria-label="When idle" className="w-full"
              options={[{ value: "stop", label: "Stop (keep disk, restarts warm)" }, { value: "down", label: "Delete the cluster" }]} />
          </Field>
        </Section>

        <Section title="Cost guard" hint="Once today's spend (UTC day) reaches the limit, launches and runs are refused.">
          <Field label="Max daily spend (USD)" error={err("max_daily_spend")}>
            <Input type="number" min={0} step={1} value={f.max_daily_spend} onChange={(e) => set("max_daily_spend", e.target.value)} invalid={bad("max_daily_spend")} placeholder="No limit" />
          </Field>
        </Section>

        <Section title="Worker image" hint="dbt-duckdb and duckdb are always installed in the worker environment.">
          <Field label="Python version" error={err("python")}><Input value={f.python} onChange={(e) => set("python", e.target.value)} invalid={bad("python")} placeholder="3.12" wrapperClassName="w-[160px]" /></Field>
          <Field label="Extra pip packages" hint="One requirement per line." error={err("packages")}>
            <TextArea value={f.packages} onChange={(e) => set("packages", e.target.value)} invalid={bad("packages")} placeholder={"pandas\nrequests==2.32.0"} className="font-mono" />
          </Field>
          {cloud && (
            <Field label="Setup commands" hint="Shell commands run once when a cluster is created." error={err("setup")}>
              <TextArea value={f.setup} onChange={(e) => set("setup", e.target.value)} invalid={bad("setup")} className="font-mono" />
            </Field>
          )}
        </Section>
      </div>
    </Dialog>
  );
}
