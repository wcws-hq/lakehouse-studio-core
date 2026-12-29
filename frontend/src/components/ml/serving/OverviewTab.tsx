// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import type { ReactNode } from "react";
import Link from "next/link";
import { Activity, Cpu, Gauge, MemoryStick, Percent, Plug, Server, Settings2, Timer, TriangleAlert } from "lucide-react";
import { formatDate } from "@/components/workspace/ui";
import { Table, type Column } from "@/components/shell";
import { Card, ErrorBox, StatCard, TagPill, fmtAgo, linkCls } from "../ui";
import type { Endpoint } from "./types";
import { CopyIconButton, STATE_LABEL, StateBadge, invocationsUrl, modelHref, refLabel } from "./shared";

const ms = (v: number | null) => (v == null ? "-" : `${v.toFixed(v < 10 ? 1 : 0)} ms`);

export function OverviewTab({ endpoint: e }: { endpoint: Endpoint }) {
  const url = invocationsUrl(e);
  const columns: Column<Endpoint>[] = [
    { key: "status", header: "Status", width: "140px", cell: (r) => <StateBadge endpoint={r} /> },
    { key: "entity", header: "Served entity", cell: (r) => <Link href={modelHref(r.model_name)} className={linkCls} title={r.model_name}>{r.model_name}</Link> },
    { key: "version", header: "Version", width: "22%", cell: (r) => <span>{refLabel(r)}{r.ref_type === "alias" && r.resolved_version ? <span className="text-[var(--muted)]"> (Version {r.resolved_version})</span> : null}</span> },
    { key: "traffic", header: "Traffic", width: "90px", cell: () => "100%" },
    { key: "compute", header: "Compute", width: "30%", cell: (r) => `${r.workers} ${r.workers === 1 ? "worker" : "workers"}, ${r.scale_to_zero ? `scales to zero after ${r.idle_minutes} min` : "always on"}` },
  ];
  const tags = Object.entries(e.tags);
  const about: [string, ReactNode][] = [
    ["Task", e.task ?? "-"], ["Created by", e.created_by], ["Created", formatDate(e.created_at)], ["Last modified", fmtAgo(e.updated_at)],
    ["Last request", e.last_request_at ? fmtAgo(e.last_request_at) : "Never"], ["Model URI", <span key="u" className="mono break-all text-[12px]">{e.model_uri}</span>],
    ["Description", e.description || "-"],
  ];
  const usage = e.usage;

  return (
    <div className="grid grid-cols-1 gap-6 xl:grid-cols-[minmax(0,1fr)_320px]">
      <div className="min-w-0 space-y-4">
        {e.status === "failed" && e.error && <ErrorBox><span className="whitespace-pre-wrap">{e.error}</span></ErrorBox>}
        <div className="flex min-h-[54px] items-stretch overflow-hidden rounded-lg border border-[var(--line)] bg-[var(--panel)]">
          <div className={`flex items-center px-4 ${e.status === "ready" ? "bg-[var(--ok-bg)]" : "bg-[var(--raised)]"}`}><StateBadge endpoint={e} /></div>
          <div className="mono flex min-w-0 flex-1 items-center justify-between gap-3 px-4 text-[13px]">
            <span className="truncate" aria-label="Invocation URL">{url}</span>
            <CopyIconButton text={url} label="Copy invocation URL" what="URL" />
          </div>
        </div>
        {e.status === "scaled_to_zero" && (
          <div className="text-[var(--muted)]">{STATE_LABEL[e.status]}: the model server is stopped after {e.idle_minutes} minutes without requests. The next request starts it again.</div>
        )}

        <Card title="Active configuration" icon={<Settings2 />} hue="blue" flush>
          <Table columns={columns} rows={[e]} rowKey={(r) => r.name} />
        </Card>

        <Card title="Traffic, last 24 hours" icon={<Activity />} hue="cyan">
          <div className="grid grid-cols-2 gap-3 md:grid-cols-3 2xl:grid-cols-5">
            <StatCard label="Requests" value={e.requests_24h} icon={<Activity />} hue="blue" />
            <StatCard label="Errors" value={<span className={e.errors_24h > 0 ? "text-[var(--err)]" : undefined}>{e.errors_24h}</span>} icon={<TriangleAlert />} hue="rose"
              hint="Requests that returned a status of 400 or higher" />
            <StatCard label="Latency p50" value={ms(e.p50_ms)} icon={<Timer />} hue="amber" />
            <StatCard label="Latency p99" value={ms(e.p99_ms)} icon={<Gauge />} hue="violet" />
            <StatCard label="Error rate" value={e.requests_24h ? `${((e.errors_24h / e.requests_24h) * 100).toFixed(1)}%` : "-"} icon={<Percent />} hue="emerald" />
          </div>
        </Card>

        <Card title="Model server process" icon={<Server />} hue="emerald">
          {usage ? (
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
              <StatCard label="CPU now" value={`${usage.cpu_percent}%`} icon={<Cpu />} hue="emerald" hint="Share of one core used by the model server, sampled when this page loaded" />
              <StatCard label="Memory now" value={usage.memory_mb >= 1024 ? `${(usage.memory_mb / 1024).toFixed(2)} GB` : `${Math.round(usage.memory_mb)} MB`} icon={<MemoryStick />} hue="violet"
                hint="Resident memory of the model server and its workers" />
              <StatCard label="Port" value={e.port} icon={<Plug />} hue="cyan" />
            </div>
          ) : e.sandboxed ? <div className="text-[var(--muted)]">The model server runs inside the execution sandbox, so CPU and memory are not reported here.</div>
            : <div className="text-[var(--muted)]">The model server is not running, so there is no CPU or memory to report. Start the endpoint to see them.</div>}
          {e.sandboxed === false && <div className="mt-3 text-[var(--muted)]">The model runs without the execution sandbox (it is not available on this server, or an administrator turned it off), as the platform&apos;s operating system user.</div>}
        </Card>
      </div>

      <aside aria-label="About this endpoint" className="min-w-0 self-start rounded-lg border border-[var(--line)] bg-[var(--surface-1)] p-4">
        <h2 className="mb-3 text-[12px] font-semibold uppercase tracking-wider text-[var(--muted)]">About this endpoint</h2>
        <dl className="grid grid-cols-[100px_minmax(0,1fr)] gap-x-4 gap-y-3">
          {about.map(([k, v]) => (<div key={k} className="contents"><dt className="text-[var(--muted)]">{k}</dt><dd className="min-w-0 break-words">{v}</dd></div>))}
          <dt className="text-[var(--muted)]">Tags</dt>
          <dd className="flex min-w-0 flex-wrap gap-1">{tags.length === 0 ? "-" : tags.map(([k, v]) => <TagPill key={k} k={k} v={v} />)}</dd>
        </dl>
      </aside>
    </div>
  );
}
