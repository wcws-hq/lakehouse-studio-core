// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { Ban, Layers, RefreshCw, Server, Users, XCircle } from "lucide-react";
import { api } from "@/app/lib";
import { Badge, Button, EmptyState, IconButton, Select, Table, toast, type BadgeTone, type Column } from "@/components/shell";
import Notice from "@/components/compute/Notice";
import ConfirmDialog from "@/components/compute/ConfirmDialog";
import { Panel, StatCard } from "@/components/compute/ui";
import { Pager, Search, useFetch } from "@/components/admin/ui";
import { useInstance } from "./context";
import FetchNotice from "./FetchNotice";
import { formatDuration, formatWhen } from "./connect/format";

type Session = {
  pid: number; user: string | null; database: string | null; application: string; client_address: string | null; state: string | null;
  wait_event_type: string | null; wait_event: string | null; duration_seconds: number; query: string | null;
};
type SessionPage = { sessions: Session[]; total: number; limit: number; offset: number; scope: "all" | "own"; can_end: boolean };
type Row = Record<string, string | number | null>;
type PoolerStats = { running: boolean; pools: Row[]; stats: Row[]; clients: number; version: string | null };
type LogEvent = { time: string; kind: "connect" | "disconnect" | "failed_login"; user: string | null; database: string | null; address: string; detail: string };
type ConnectionLog = { events: LogEvent[]; total: number; limit: number };

const REFRESH = [{ value: "0", label: "Not refreshed" }, { value: "2000", label: "Every 2 seconds" }, { value: "5000", label: "Every 5 seconds" }, { value: "10000", label: "Every 10 seconds" }, { value: "30000", label: "Every 30 seconds" }];
const DEFAULT_REFRESH = "5000";
const SHOW = [{ value: "all", label: "All sessions" }, { value: "busy", label: "Not idle" }, { value: "active", label: "Running a statement" }];
const KINDS = [{ value: "", label: "All events" }, { value: "connect", label: "Connects" }, { value: "disconnect", label: "Disconnects" }, { value: "failed_login", label: "Failed logins" }];
const KIND: Record<LogEvent["kind"], { tone: BadgeTone; label: string }> = { connect: { tone: "ok", label: "Connected" }, disconnect: { tone: "neutral", label: "Disconnected" }, failed_login: { tone: "err", label: "Login refused" } };
const STATE_TONE: Record<string, BadgeTone> = { active: "ok", idle: "neutral", "idle in transaction": "warn", "idle in transaction (aborted)": "err" };
const PAGE_SIZE = 50;
const LOG_ROWS = 100;
const POOLER_POLL_MS = 5000;
const QUERY_TITLE_MAX = 600;

function SessionsPanel() {
  const lb = useInstance();
  const [q, setQ] = useState("");
  const [show, setShow] = useState("all");
  const [refresh, setRefresh] = useState(DEFAULT_REFRESH);
  const [page, setPage] = useState(0);
  const [target, setTarget] = useState<{ session: Session; cancel: boolean } | null>(null);
  const params = new URLSearchParams({ page: String(page + 1), page_size: String(PAGE_SIZE), q, include_idle: String(show === "all") });
  if (show === "active") params.set("state", "active");
  const list = useFetch<SessionPage>(`/api/lakebase/${lb.ref}/activity/sessions?${params}`, Number(refresh));
  const data = list.data;
  const pages = data ? Math.max(1, Math.ceil(data.total / data.limit)) : 1;

  const columns: Column<Session>[] = [
    { key: "pid", header: "PID", width: "70px", cell: (s) => <span className="mono tnum">{s.pid}</span> },
    { key: "user", header: "User", width: "13%", cell: (s) => <span className="mono truncate" title={s.user ?? ""}>{s.user}</span> },
    { key: "db", header: "Database", width: "10%", cell: (s) => <span className="truncate">{s.database ?? "-"}</span> },
    { key: "app", header: "Application", width: "10%", cell: (s) => <span className="truncate text-[var(--muted)]" title={s.application}>{s.application || "-"}</span> },
    { key: "addr", header: "From", width: "10%", cell: (s) => <span className="mono text-[12px]">{s.client_address ?? "local"}</span> },
    { key: "state", header: "State", width: "13%", cell: (s) => <Badge tone={STATE_TONE[s.state ?? ""] ?? "neutral"} dot>{s.state ?? "unknown"}</Badge> },
    { key: "wait", header: "Waiting for", width: "11%", cell: (s) => <span className="truncate text-[var(--muted)]">{s.wait_event ? `${s.wait_event_type}: ${s.wait_event}` : "-"}</span> },
    { key: "time", header: "For", width: "70px", align: "right", cell: (s) => <span className="tnum">{formatDuration(s.duration_seconds)}</span> },
    { key: "query", header: "Last statement", cell: (s) => <span className="mono block truncate text-[12px]" title={(s.query ?? "").slice(0, QUERY_TITLE_MAX)}>{s.query || "-"}</span> },
    ...(data?.can_end ? [{ key: "actions", header: <span className="sr-only">Actions</span>, width: "72px", align: "right" as const, cell: (s: Session) => (
      <div className="flex justify-end gap-0.5">
        <IconButton label={`Cancel the statement of session ${s.pid}`} icon={<Ban />} size="sm" disabled={s.state !== "active"} onClick={() => setTarget({ session: s, cancel: true })} />
        <IconButton label={`End session ${s.pid}`} icon={<XCircle />} size="sm" onClick={() => setTarget({ session: s, cancel: false })} />
      </div>) }] : []),
  ];

  return (
    <Panel title="Sessions" description="Connections to this instance right now."
      actions={<Button icon={<RefreshCw />} onClick={list.reload}>Refresh</Button>}>
      <div className="flex flex-col gap-3">
        <div className="flex flex-wrap items-center gap-2">
          <Search value={q} onChange={(v) => { setQ(v); setPage(0); }} placeholder="Search user, database, application or statement" className="w-[340px]" />
          <Select aria-label="Show" value={show} onChange={(v) => { setShow(v); setPage(0); }} options={SHOW} className="w-[190px]" />
          <Select aria-label="Refresh" value={refresh} onChange={setRefresh} options={REFRESH} className="ml-auto w-[180px]" />
        </div>
        {data?.scope === "own" && <Notice tone="info">You see the sessions of your own credentials. Administrators see every session and what it is running.</Notice>}
        <FetchNotice error={list.error} stale={data != null} what="the sessions" onRetry={list.reload} />
        {data && data.total === 0
          ? <EmptyState compact icon={<Users size={40} className="text-[var(--muted)]" />} title="No sessions" description={q || show !== "all" ? "No session matches these filters." : data.scope === "own" ? "None of your credentials has a connection open." : "Nobody is connected right now."} />
          : <Table columns={columns} rows={data?.sessions ?? []} rowKey={(s) => String(s.pid)} loading={!data && !list.error} minWidth={1100} />}
        {data && data.total > 0 && <Pager page={page} pages={pages} onPage={setPage} total={data.total} label="in total" />}
      </div>
      {target && (
        <ConfirmDialog title={target.cancel ? `Cancel the statement of session ${target.session.pid}` : `End session ${target.session.pid}`} danger onClose={() => setTarget(null)}
          confirmLabel={target.cancel ? "Cancel statement" : "End session"}
          onConfirm={async () => {
            const done = await api<{ gone: boolean }>(`/api/lakebase/${lb.ref}/activity/sessions/${target.session.pid}/${target.cancel ? "cancel" : "terminate"}`, { method: "POST" });
            if (done.gone) toast.info(`Session ${target.session.pid} had already ended.`);
            else toast.success(target.cancel ? "The statement was cancelled." : "The session was ended.");
            list.reload();
          }}>
          {target.cancel
            ? "The running statement stops. The session stays connected."
            : <>The connection of <span className="mono">{target.session.user}</span> is closed and anything it is doing is rolled back.</>}
          <div className="mt-2 text-[var(--muted)]">Connections the platform itself uses cannot be ended from here.</div>
        </ConfirmDialog>
      )}
    </Panel>
  );
}

function PoolerPanel() {
  const lb = useInstance();
  const pooler = useFetch<PoolerStats>(`/api/lakebase/${lb.ref}/activity/pooler`, POOLER_POLL_MS);
  const [kind, setKind] = useState("");
  const log = useFetch<ConnectionLog>(`/api/lakebase/${lb.ref}/activity/connections?limit=${LOG_ROWS}&kind=${kind}`, POOLER_POLL_MS);
  const num = (r: Row, k: string) => String(r[k] ?? 0);

  const poolColumns: Column<Row>[] = [
    { key: "database", header: "Database", cell: (r) => String(r.database) }, { key: "user", header: "User", cell: (r) => <span className="mono">{String(r.user)}</span> },
    { key: "cl_active", header: "Clients working", width: "140px", align: "right", cell: (r) => <span className="tnum">{num(r, "cl_active")}</span> },
    { key: "cl_waiting", header: "Clients waiting", width: "140px", align: "right", cell: (r) => <span className="tnum">{num(r, "cl_waiting")}</span> },
    { key: "sv_active", header: "Server busy", align: "right", cell: (r) => <span className="tnum">{num(r, "sv_active")}</span> },
    { key: "sv_idle", header: "Server idle", align: "right", cell: (r) => <span className="tnum">{num(r, "sv_idle")}</span> },
    { key: "maxwait", header: "Longest wait (s)", width: "150px", align: "right", cell: (r) => <span className="tnum">{num(r, "maxwait")}</span> },
    { key: "pool_mode", header: "Mode", cell: (r) => String(r.pool_mode) },
  ];
  const statColumns: Column<Row>[] = [
    { key: "database", header: "Database", cell: (r) => String(r.database) },
    { key: "xacts", header: "Transactions", align: "right", cell: (r) => <span className="tnum">{num(r, "total_xact_count")}</span> },
    { key: "queries", header: "Statements", align: "right", cell: (r) => <span className="tnum">{num(r, "total_query_count")}</span> },
    { key: "avg", header: "Average statement (us)", width: "190px", align: "right", cell: (r) => <span className="tnum">{num(r, "avg_query_time")}</span> },
    { key: "in", header: "Received (bytes)", align: "right", cell: (r) => <span className="tnum">{num(r, "total_received")}</span> },
    { key: "out", header: "Sent (bytes)", align: "right", cell: (r) => <span className="tnum">{num(r, "total_sent")}</span> },
  ];
  const logColumns: Column<LogEvent>[] = [
    { key: "time", header: "Time", width: "170px", cell: (e) => formatWhen(e.time) },
    { key: "kind", header: "Event", width: "140px", cell: (e) => <Badge tone={KIND[e.kind].tone} dot>{KIND[e.kind].label}</Badge> },
    { key: "user", header: "User", width: "20%", cell: (e) => <span className="mono truncate">{e.user ?? "-"}</span> },
    { key: "db", header: "Database", width: "14%", cell: (e) => e.database ?? "-" },
    { key: "addr", header: "From", width: "14%", cell: (e) => <span className="mono text-[12px]">{e.address}</span> },
    { key: "detail", header: "Detail", cell: (e) => <span className="truncate text-[var(--muted)]" title={e.detail}>{e.detail}</span> },
  ];

  return (
    <>
      <Panel title="Connection pooler" description="PgBouncer's view of its pools. Counters since the endpoint started.">
        <FetchNotice error={pooler.error} stale={pooler.data != null} what="the pooler figures" onRetry={pooler.reload} />
        {pooler.data && !pooler.data.running && <EmptyState compact title="The connection endpoint is off" description="Turn it on under Connect to see pools and traffic here." />}
        {pooler.data?.running && (
          <div className="flex flex-col gap-4">
            <div className="grid gap-3 md:grid-cols-3">
              <StatCard icon={<Users />} hue="blue" label="Clients connected" value={pooler.data.clients} />
              <StatCard icon={<Layers />} hue="violet" label="Pools" value={pooler.data.pools.length} />
              <StatCard icon={<Server />} hue="cyan" label="PgBouncer" value={pooler.data.version ?? "-"} />
            </div>
            <Table columns={poolColumns} rows={pooler.data.pools} rowKey={(r) => `${r.database}/${r.user}`} minWidth={900} empty={<span className="text-[var(--muted)]">No pool has been used yet.</span>} />
            <Table columns={statColumns} rows={pooler.data.stats} rowKey={(r) => String(r.database)} minWidth={900} empty={<span className="text-[var(--muted)]">No traffic yet.</span>} />
          </div>
        )}
        {!pooler.data && !pooler.error && <div aria-busy="true" className="py-6 text-[var(--muted)]">Loading</div>}
      </Panel>
      <Panel title="Connection log" description="Recent connects, disconnects and refused logins from the pooler log. No passwords are ever logged."
        actions={<Select aria-label="Event" value={kind} onChange={setKind} options={KINDS} className="w-[170px]" />}>
        <FetchNotice error={log.error} stale={log.data != null} what="the connection log" onRetry={log.reload} />
        <Table columns={logColumns} rows={log.data?.events ?? []} rowKey={(_e, i) => String(i)} loading={!log.data && !log.error} minWidth={820}
          empty={<span className="text-[var(--muted)]">Nothing logged yet.</span>} />
        {log.data && log.data.total > log.data.events.length && <div className="pt-2 text-[12px] text-[var(--muted)]">Showing the newest {log.data.events.length} of {log.data.total}.</div>}
      </Panel>
    </>
  );
}

export default function ActivityTab() {
  const lb = useInstance();
  const me = useFetch<{ permissions?: string[] }>("/api/settings/whoami");
  const manager = !!me.data?.permissions?.includes("engines.manage");
  const pooled = lb.instance?.capabilities.connect.available ?? false;
  return (
    <div className="flex flex-col gap-4">
      <SessionsPanel />
      {manager && pooled && <PoolerPanel />}
    </div>
  );
}
