// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Clock, Copy, Network, RefreshCw, ScrollText } from "lucide-react";
import { useState } from "react";
import ExportControl from "@/components/ops/audit/ExportControl";
import ForwardingDialog from "@/components/ops/audit/ForwardingDialog";
import IntegrityPanel from "@/components/ops/audit/IntegrityPanel";
import RetentionDialog from "@/components/ops/audit/RetentionDialog";
import type { AuditOps } from "@/components/ops/audit/types";
import { Button, EmptyState, Table, copyText, type Column } from "@/components/shell";
import { Page } from "./SettingsShell";
import type { AuditItem, AuditPage as AuditData, Principal } from "./types";
import { ErrorBanner, fmtTime, Pager, Search, Select, StatusDot, useFetch } from "./ui";

const PAGE = 25;
const SECURITY_TRAIL = [{ label: "Workspace settings" }, { label: "Security", href: "/settings/workspace/security" }];

function Details({ item }: { item: AuditItem }) {
  if (!item.details) return <span className="text-[var(--muted)]">-</span>;
  return <span className="mono line-clamp-2 break-all text-[12px] text-[var(--muted)]" title={JSON.stringify(item.details)}>{JSON.stringify(item.details)}</span>;
}

/** The request's trace id: short on screen, the full id on hover and in the clipboard. */
function Trace({ id }: { id: string }) {
  return (
    <button type="button" title={`Copy trace ID ${id}`} aria-label={`Copy trace ID ${id}`} onClick={() => void copyText(id, "Trace ID")}
      className="mono inline-flex items-center gap-1 rounded text-[12px] text-[var(--muted)] hover:text-[var(--text)]">
      {id.slice(0, 8)}<Copy size={12} aria-hidden />
    </button>
  );
}

export default function AuditPage() {
  const [q, setQ] = useState("");
  const [actor, setActor] = useState("");
  const [area, setArea] = useState("");
  const [page, setPage] = useState(0);
  const [dialog, setDialog] = useState<"retention" | "forwarding" | null>(null);
  const me = useFetch<Principal>("/api/settings/whoami");
  const isAdmin = me.data?.permissions?.includes("admin.manage") ?? false;
  const canRead = me.data?.permissions?.includes("audit.read") ?? false;
  const denied = !!me.data && !canRead; // nothing is requested without audit.read, so a person without it sees the reason in place instead of a failing request
  const ops = useFetch<AuditOps>(canRead ? "/api/ops/audit" : null);
  const params = new URLSearchParams({ limit: String(PAGE), offset: String(page * PAGE) });
  if (q) params.set("q", q);
  if (actor) params.set("actor", actor);
  if (area) params.set("action", area);
  const log = useFetch<AuditData>(canRead ? `/api/settings/audit?${params}` : null, 5000);
  const data = log.data;
  const pages = data ? Math.ceil(data.total / PAGE) : 0;
  const areas = ["user", "service_principal", "group", "role", "token", "settings", "engine", "warehouse", "permission", "destination"];

  const columns: Column<AuditItem>[] = [
    { key: "time", header: "Time", width: "200px", className: "whitespace-normal!", cell: (i) => <><div className="whitespace-nowrap">{fmtTime(i.ts)}</div>{i.trace_id && <Trace id={i.trace_id} />}</> },
    { key: "actor", header: "Actor", width: "15%", className: "whitespace-normal! break-all", cell: (i) => i.actor },
    { key: "action", header: "Action", width: "18%", className: "whitespace-normal! break-all", cell: (i) => <span className="mono text-[12px]">{i.action}</span> },
    { key: "target", header: "Target", width: "14%", className: "whitespace-normal! break-all", cell: (i) => i.target_name ?? i.target_id ?? "-" },
    { key: "outcome", header: "Outcome", width: "100px", cell: (i) => <StatusDot status={i.outcome} /> },
    { key: "details", header: "Details", className: "whitespace-normal!", cell: (i) => <Details item={i} /> },
  ];

  return (
    <Page trail={SECURITY_TRAIL} title="Audit log" icon={<ScrollText />} iconHue="cyan" description="Every change made through the workspace, with who made it."
      right={<>
        {canRead && <ExportControl filters={{ actor, action: area, q }} />}
        {isAdmin && ops.data && <Button icon={<Clock />} onClick={() => setDialog("retention")}>Retention</Button>}
        {isAdmin && ops.data && <Button icon={<Network />} onClick={() => setDialog("forwarding")}>Forwarding</Button>}
        <Button icon={<RefreshCw />} onClick={() => { log.reload(); ops.reload(); }}>Refresh</Button>
      </>}>
      {denied && <ErrorBanner>requires permission audit.read</ErrorBanner>}
      {log.error && <ErrorBanner>{log.error}</ErrorBanner>}
      {ops.error && !log.error && <ErrorBanner>{ops.error}</ErrorBanner>}
      {ops.data && <IntegrityPanel chain={ops.data.chain} onVerified={ops.reload} />}
      {!denied && (data || !log.error) && (
        <>
          <div className="mb-4 flex flex-wrap items-center gap-3">
            <Search className="w-72" value={q} onChange={(v) => { setQ(v); setPage(0); }} placeholder="Search actor, action or target" />
            <Select label="Filter by actor" value={actor} onChange={(v) => { setActor(v); setPage(0); }} className="w-56"
              options={[{ value: "", label: "All actors" }, ...(data?.actors ?? []).map((a) => ({ value: a, label: a }))]} />
            <Select label="Filter by area" value={area} onChange={(v) => { setArea(v); setPage(0); }} className="w-48"
              options={[{ value: "", label: "All areas" }, ...areas.map((a) => ({ value: a, label: a }))]} />
          </div>
          <Table columns={columns} rows={data?.items ?? []} rowKey={(i) => String(i.id)} loading={!data && !log.error}
            empty={<EmptyState art="search" title="No audit entries match" description="Change the search or filters to see more entries." />} />
          {data && <Pager page={page} pages={pages} onPage={setPage} total={data.total} label="entries" />}
        </>
      )}
      {dialog === "retention" && ops.data && <RetentionDialog retention={ops.data.retention} onSaved={ops.reload} onClose={() => setDialog(null)} />}
      {dialog === "forwarding" && ops.data && <ForwardingDialog forward={ops.data.forward} onChanged={ops.reload} onClose={() => setDialog(null)} />}
    </Page>
  );
}
