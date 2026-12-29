// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { X } from "lucide-react";
import { api } from "@/app/lib";
import { useHasPermission } from "@/components/auth/session";
import { Check, fmtMs, fmtTime, useFetch } from "@/components/admin/ui";
import { Badge, Button, Dialog, Field, IconButton, Input, Skeleton, Table, Tabs, toast, type Column } from "@/components/shell";
import type { Host } from "@/components/cloud/types";
import Notice from "./Notice";
import type { ComputeResource, ConfigField, EngineInfo, ResourceEvent } from "./types";
import { CopyField, EngineStatus, Rows } from "./ui";

type Value = string | number | boolean;

function showValue(v: Value | undefined): string {
  if (v === undefined || v === "") return "None";
  return typeof v === "boolean" ? (v ? "Yes" : "No") : String(v);
}

export function ConfigDialog({ engine, onClose, onSaved }: { engine: EngineInfo; onClose: () => void; onSaved: () => void }) {
  const [draft, setDraft] = useState<Record<string, Value>>(() =>
    Object.fromEntries(engine.fields.map((f) => [f.key, f.type === "password" ? "" : engine.config[f.key] ?? ""])));
  const [busy, setBusy] = useState<"test" | "save" | null>(null);
  const body = JSON.stringify({ config: draft });
  const base = `/api/engines/${encodeURIComponent(engine.name)}`;

  function parse(f: ConfigField, raw: string): Value {
    return f.type === "int" ? (raw === "" ? NaN : Number(raw)) : raw;
  }

  async function test() {
    setBusy("test");
    try {
      const h = await api<{ status: string; detail: string }>(`${base}/test`, { method: "POST", body });
      const text = `${h.status}: ${h.detail}`;
      if (h.status === "ready") toast.success(text); else toast.error(text);
    } catch (e) {
      toast.error(e);
    } finally {
      setBusy(null);
    }
  }

  async function save() {
    setBusy("save");
    try {
      await api(`${base}/config`, { method: "PUT", body });
      toast.success(`${engine.label} settings saved`);
      onSaved();
      onClose();
    } catch (e) {
      toast.error(e);
      setBusy(null);
    }
  }

  return (
    <Dialog title={`Configure ${engine.label}`} onClose={onClose} width={560} dismissOnBackdrop={false}
      footer={<>
        <Button className="mr-auto" loading={busy === "test"} disabled={busy === "save"} onClick={test}>Test connection</Button>
        <Button onClick={onClose} disabled={busy !== null}>Cancel</Button>
        <Button variant="primary" loading={busy === "save"} disabled={busy === "test"} onClick={save}>Save</Button>
      </>}>
      <div className="flex flex-col gap-4">
        {engine.name === "spark" && <Notice tone="warn">Saving stops the running Spark session. New settings apply when it starts again.</Notice>}
        {engine.fields.map((f) => f.type === "bool" ? (
          <div key={f.key}>
            <Check checked={draft[f.key] === true} onChange={(v) => setDraft({ ...draft, [f.key]: v })}>{f.label}</Check>
            {f.help && <div className="mt-1 text-[12px] text-[var(--muted)]">{f.help}</div>}
          </div>
        ) : (
          <Field key={f.key} label={f.label} hint={f.help}>
            <Input aria-label={f.label} wrapperClassName="w-full" type={f.type === "password" ? "password" : f.type === "int" ? "number" : "text"}
              autoComplete="off" placeholder={f.type === "password" && engine.config.has_password ? "Unchanged" : undefined}
              value={typeof draft[f.key] === "number" && Number.isNaN(draft[f.key]) ? "" : String(draft[f.key])}
              onChange={(e) => setDraft({ ...draft, [f.key]: parse(f, e.target.value) })} />
          </Field>
        ))}
      </div>
    </Dialog>
  );
}

function eventLabel(action: string): string {
  const text = action.replace(/[._]/g, " ");
  return text[0].toUpperCase() + text.slice(1);
}

function eventDetails(d: Record<string, unknown> | null): string {
  if (!d) return "";
  return Object.entries(d).map(([k, v]) => `${k.replace(/_/g, " ")}: ${typeof v === "object" ? JSON.stringify(v) : String(v)}`).join(", ");
}

const EVENT_COLUMNS: Column<ResourceEvent>[] = [
  { key: "ts", header: "Time", width: "150px", cell: (e) => <span className="whitespace-nowrap text-[var(--muted)]">{fmtTime(e.ts)}</span> },
  { key: "event", header: "Event", cell: (e) => (
    <div className="min-w-0 whitespace-normal leading-5">
      <div className="flex items-center gap-2">{eventLabel(e.action)}{e.outcome !== "success" && <Badge tone={e.outcome === "denied" ? "warn" : "err"}>{e.outcome}</Badge>}</div>
      {eventDetails(e.details) && <div className="break-words text-[12px] text-[var(--muted)]">{eventDetails(e.details)}</div>}
    </div>
  ) },
  { key: "actor", header: "By", width: "110px", cell: (e) => e.actor },
];

function EventLog({ resource }: { resource: ComputeResource }) {
  const events = useFetch<{ events: ResourceEvent[] }>(`/api/compute/resources/${resource.kind}/${encodeURIComponent(resource.id)}/events`, 10000);
  if (events.error) return <Notice>{events.error}</Notice>;
  return (
    <Table columns={EVENT_COLUMNS} rows={events.data?.events ?? []} rowKey={(e) => String(e.id)} loading={!events.data} className="[&_td]:h-auto [&_td]:whitespace-normal [&_td]:py-2"
      empty={<div className="py-10 text-center text-[var(--muted)]">No events have been recorded for this resource.</div>} />
  );
}

function DetailSkeleton() {
  return <div role="status" aria-label="Loading" className="flex flex-col gap-3">{[0, 1, 2, 3, 4].map((i) => <Skeleton key={i} className="h-5" style={{ width: `${90 - i * 9}%` }} />)}</div>;
}

function EngineDetails({ resource, onConfigure }: { resource: ComputeResource; onConfigure: (e: EngineInfo) => void }) {
  const info = useFetch<EngineInfo>(`/api/engines/${encodeURIComponent(resource.id)}`);
  const canManage = useHasPermission("engines.manage"); // changing an engine needs it; the server answers 403 otherwise
  const e = info.data;
  if (info.error) return <Notice>{info.error}</Notice>;
  if (!e) return <DetailSkeleton />;
  const labels = Object.fromEntries(e.fields.map((f) => [f.key, f.label]));
  const config = Object.entries(e.config).filter(([k]) => k !== "has_password");
  return (
    <div className="flex flex-col gap-5">
      <p className="text-[var(--muted)]">{e.description}</p>
      <Rows rows={[
        ["Status", <EngineStatus key="s" status={e.status} />],
        ["Detail", e.detail],
        ["Version", e.version ?? "None"],
        ["Latency", fmtMs(e.latency_ms)],
        ["SQL warehouses", e.warehouses > 0 ? <Link key="w" href="/compute/sql-warehouses" className="text-[var(--link)] hover:underline">{e.warehouses}</Link> : "0"],
        ["Default engine", e.is_default ? "Yes" : "No"],
      ]} />
      <div>
        <div className="mb-2 flex items-center font-semibold">Configuration
          {e.fields.length > 0 && canManage && <Button size="sm" className="ml-auto" onClick={() => onConfigure(e)}>Edit</Button>}
        </div>
        {config.length === 0 && !("has_password" in e.config) ? <p className="text-[var(--muted)]">{canManage ? "This engine has no connection settings." : "Connection settings are shown to people with the engines.manage permission."}</p> : (
          <Rows rows={[
            ...config.map(([k, v]): [string, ReactNode] => [labels[k] ?? k.replace(/_/g, " "), <span key={k} className="mono text-[12px]">{showValue(v)}</span>]),
            ...("has_password" in e.config ? [["Password", e.config.has_password ? "Stored" : "Not set"] as [string, ReactNode]] : []),
          ]} />
        )}
      </div>
      {e.dbt_profile && (
        <div>
          <div className="mb-2 font-semibold">dbt profile</div>
          <CopyField noun="dbt profile" value={e.dbt_profile} multiline />
          <div className="mt-1.5 text-[12px] text-[var(--muted)]">Merge this into profiles.yml and run dbt with --target {e.name}.</div>
        </div>
      )}
    </div>
  );
}

function HostDetails({ resource }: { resource: ComputeResource }) {
  const host = useFetch<Host>(`/api/remote/hosts/${encodeURIComponent(resource.id)}`);
  const h = host.data;
  if (host.error) return <Notice>{host.error}</Notice>;
  if (!h) return <DetailSkeleton />;
  const installed = Object.entries(h.worker?.components ?? {}).filter(([, c]) => c?.installed).map(([k, c]) => `${k}${c?.version ? ` ${c.version}` : ""}`);
  return (
    <div className="flex flex-col gap-5">
      <Rows rows={[
        ["Status", <span key="s" className="flex flex-col items-start gap-1"><EngineStatus status={resource.status} /><span className="text-[var(--muted)]">{resource.detail}</span></span>],
        ...(h.address === undefined ? [] : [["Address", <span key="a" className="mono text-[12px]">{h.address}:{h.port}</span>] as [string, ReactNode], ["User", h.user ?? ""] as [string, ReactNode]]),
        ["Host key", h.host_key ? `Pinned (${h.host_key.fingerprint.slice(0, 24)})` : "Not pinned"],
        ["Latency", fmtMs(h.latency_ms)],
        ["Worker components", installed.length ? installed.join(", ") : "None installed"],
        ["Engine", h.engine ?? "Not registered"],
        ["Created", `${fmtTime(h.created_at)} by ${resource.creator}`],
      ]} />
      <Link href={`/compute/clouds/${h.id}`} className="w-fit text-[var(--link)] hover:underline">Open host page</Link>
    </div>
  );
}

type DrawerTab = "details" | "events";

/** Right-hand drawer with the details and the event log of one compute resource. */
export default function ResourceDrawer({ resource, onClose, onConfigure }: { resource: ComputeResource; onClose: () => void; onConfigure: (e: EngineInfo) => void }) {
  const [tab, setTab] = useState<DrawerTab>("details");
  const panel = useRef<HTMLElement>(null);
  useEffect(() => {
    const opener = document.activeElement as HTMLElement | null;
    panel.current?.focus();
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape") onClose(); };
    window.addEventListener("keydown", onKey);
    return () => { window.removeEventListener("keydown", onKey); opener?.focus?.(); };
  }, [onClose]);
  return (
    <div className="ls-fade fixed inset-0 z-40 bg-[var(--overlay)] backdrop-blur-[4px]" onMouseDown={(e) => { if (e.target === e.currentTarget) onClose(); }}>
      <aside ref={panel} tabIndex={-1} role="dialog" aria-label={`${resource.name} details`}
        className="absolute inset-y-0 right-0 flex w-[560px] max-w-full flex-col border-l border-[var(--line-strong)] bg-[var(--panel)] text-[13px] shadow-[var(--shadow-menu)] outline-none">
        <div className="flex items-start gap-3 px-6 pb-3 pt-5">
          <div className="min-w-0 flex-1">
            <h2 className="truncate text-[18px] font-semibold leading-7 tracking-[-0.01em]">{resource.name}</h2>
            <div className="mt-1 flex items-center gap-2"><Badge tone="info">{resource.type}</Badge>{resource.engine && <span className="mono truncate text-[12px] text-[var(--muted)]">{resource.engine}</span>}</div>
          </div>
          <IconButton label="Close" icon={<X />} tooltip={false} onClick={onClose} className="-mr-2" />
        </div>
        <Tabs className="mx-6" value={tab} onChange={setTab} tabs={[{ value: "details", label: "Details" }, { value: "events", label: "Event log" }]} />
        <div className="min-h-0 flex-1 overflow-auto px-6 py-4">
          {tab === "events" ? <EventLog resource={resource} /> : resource.kind === "engine" ? <EngineDetails resource={resource} onConfigure={onConfigure} /> : <HostDetails resource={resource} />}
        </div>
      </aside>
    </div>
  );
}
