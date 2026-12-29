// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { ShieldAlert, X } from "lucide-react";
import Link from "next/link";
import { useState } from "react";
import { Search } from "@/components/admin/ui";
import { fmtMs } from "@/components/ops/dashboard/ui";
import { Badge, Button, Dialog, Select, Table, Tooltip, type Column } from "@/components/shell";
import { PAGE_SIZE, TRACE_ID_SHAPE, isoAgo, qs, traceHref, useDebounced, useDx, userHref, type DiagAccess } from "./api";
import { TraceView } from "./TraceTab";
import type { ActivityRow, Paged } from "./types";
import { FilterBar, ListPager, LoadError, StatusCode, TraceId, When } from "./ui";
import { UserPicker } from "./UserPicker";

const METHODS = ["", "GET", "POST", "PUT", "PATCH", "DELETE"].map((m) => ({ value: m, label: m || "Any method" }));
const CLASSES = ["", "2xx", "3xx", "4xx", "5xx"].map((c) => ({ value: c, label: c || "Any status" }));
const WINDOWS = [
  { value: "", label: "Any time", ms: 0 },
  { value: "1h", label: "Last hour", ms: 3_600_000 },
  { value: "24h", label: "Last 24 hours", ms: 86_400_000 },
  { value: "7d", label: "Last 7 days", ms: 7 * 86_400_000 },
];

export function ActivityTab({ access }: { access: DiagAccess }) {
  const [method, setMethod] = useState("");
  const [statusClass, setStatusClass] = useState("");
  const [route, setRoute] = useState("");
  const [trace, setTrace] = useState("");
  const [windowKey, setWindowKey] = useState("");
  const [since, setSince] = useState("");
  const [user, setUser] = useState<{ id: string; username: string } | null>(null);
  const [paging, setPaging] = useState({ key: "", offset: 0 });
  const [open, setOpen] = useState<string | null>(null);
  const droute = useDebounced(route);
  const dtrace = useDebounced(trace).trim();
  const traceBad = dtrace !== "" && !TRACE_ID_SHAPE.test(dtrace);

  const key = JSON.stringify([method, statusClass, droute, dtrace, since, user?.id]);
  const offset = paging.key === key ? paging.offset : 0;
  const list = useDx<Paged<ActivityRow>>(traceBad ? null : `/activity${qs({
    method, status: statusClass, route: droute.trim(), trace_id: dtrace, user: user?.id, since, limit: PAGE_SIZE, offset,
  })}`);
  const { data, error } = list;
  const filtered = method || statusClass || droute || dtrace || since || user;

  const columns: Column<ActivityRow>[] = [
    { key: "ts", header: "Time", width: "124px", cell: (r) => <When iso={r.ts} /> },
    { key: "method", header: "Method", width: "76px", cell: (r) => <span className="mono text-[12px]">{r.method}</span> },
    { key: "route", header: "Route", cell: (r) => <span title={r.route}>{r.route}</span> },
    { key: "status", header: "Status", width: "88px", cell: (r) => <StatusCode status={r.status} /> },
    { key: "latency", header: "Time taken", width: "96px", align: "right", cell: (r) => <span className="tnum">{fmtMs(r.latency_ms)}</span> },
    ...(access.users ? [{
      key: "user", header: "User", width: "140px",
      cell: (r: ActivityRow) => (r.user_id && r.username ? <Link href={userHref(r.user_id)} onClick={(e) => e.stopPropagation()} className="text-[var(--link)] hover:underline">{r.username}</Link> : <span className="text-[var(--muted)]">{r.token_id ? "API token" : "anonymous"}</span>),
    }] : []),
    { key: "env", header: "Env", width: "88px", cell: (r) => <span className="text-[var(--muted)]">{r.environment ?? ""}</span> },
    {
      key: "flags", header: "", width: "132px",
      cell: (r) => (r.scope_denied
        ? <Tooltip label={`The token lacked scope ${r.scope_denied}`}><span className="inline-flex"><Badge tone="warn" icon={<ShieldAlert />}>scope denied</Badge></span></Tooltip>
        : null),
    },
    { key: "trace", header: "Trace", width: "130px", cell: (r) => <span onClick={(e) => e.stopPropagation()}><TraceId id={r.trace_id ?? r.request_id} /></span> },
  ];

  return (
    <div>
      <FilterBar>
        <Select aria-label="Method" value={method} onChange={setMethod} options={METHODS} />
        <Select aria-label="Status class" value={statusClass} onChange={setStatusClass} options={CLASSES} />
        <Select aria-label="Time window" value={windowKey} onChange={(v) => { setWindowKey(v); const w = WINDOWS.find((x) => x.value === v); setSince(w && w.ms > 0 ? isoAgo(w.ms) : ""); }} options={WINDOWS} />
        <Search value={route} onChange={setRoute} placeholder="Route contains" className="w-[180px]" />
        <Search value={trace} onChange={setTrace} placeholder="Trace or request ID" className="w-[220px]" />
        {access.users && (user
          ? <Badge tone="info" className="h-8 pl-3 pr-1.5">User {user.username}<button type="button" aria-label="Clear user filter" onClick={() => setUser(null)} className="ml-1 flex rounded p-0.5 hover:bg-[var(--hover)]"><X size={12} /></button></Badge>
          : <UserPicker label="Filter by user" placeholder="Filter by user" className="w-[200px]" onPick={(u) => setUser({ id: u.id, username: u.username })} />)}
        {filtered && <Button variant="ghost" size="sm" onClick={() => { setMethod(""); setStatusClass(""); setRoute(""); setTrace(""); setWindowKey(""); setSince(""); setUser(null); }}>Clear filters</Button>}
      </FilterBar>
      {traceBad && <p role="alert" className="mb-2 text-[13px] text-[var(--err)]">A trace or request ID is 8 to 64 letters, digits, dots, dashes or underscores.</p>}

      {error && !data ? <LoadError error={error} onRetry={list.refresh} what="the request log" /> : (
        <div className={list.fetching && data ? "opacity-70 transition-opacity" : undefined} aria-busy={list.fetching}>
          <Table columns={columns} rows={data?.items ?? []} rowKey={(r) => String(r.id)} loading={!data && !traceBad} minWidth={1000}
            onRowClick={(r) => { const id = r.trace_id ?? r.request_id; if (id) setOpen(id); }}
            empty={<p className="px-3 py-10 text-center text-[var(--muted)]">{filtered ? "No requests match these filters." : "No requests recorded yet. Activity capture may be turned off in Settings."}</p>} />
          <ListPager total={data?.total ?? 0} offset={offset} onOffset={(o) => setPaging({ key, offset: o })} label="requests" />
        </div>
      )}

      {open && (
        <Dialog title="Trace" width={920} onClose={() => setOpen(null)} description="Everything the server recorded for this request."
          footer={<Button href={traceHref(open)}>Open in the Trace tab</Button>}>
          <TraceView id={open} />
        </Dialog>
      )}
    </div>
  );
}
