// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Pause, Play, Trash2 } from "lucide-react";
import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import { Badge, Button, StatusDot, Table, type BadgeTone, type Column } from "@/components/shell";
import { issueHref, liveUrl, userHref } from "./api";
import type { LiveOccurrence } from "./types";
import { StatusBadge, TraceId, TypeBadge, When } from "./ui";

/** Newest rows kept on screen; older ones fall off so a busy stream never grows the page without bound. */
const MAX_ROWS = 200;
/** Wait before reconnecting after a drop, doubling up to the last value. */
const BACKOFF_MS = [1000, 2000, 5000, 10_000, 30_000];
/** The server closes the stream every 30 minutes and sends a keepalive comment every 15 seconds; a silent link for longer than this is replaced. */
const SILENCE_MS = 60_000;

type Conn = "connecting" | "live" | "reconnecting" | "paused";
const CONN: Record<Conn, { tone: BadgeTone; text: string }> = {
  connecting: { tone: "info", text: "Connecting" },
  live: { tone: "ok", text: "Live" },
  reconnecting: { tone: "warn", text: "Reconnecting" },
  paused: { tone: "neutral", text: "Paused" },
};

const columns: Column<LiveOccurrence>[] = [
  { key: "ts", header: "Time", width: "112px", cell: (o) => <When iso={o.ts} /> },
  { key: "type", header: "Type", width: "96px", cell: (o) => <TypeBadge type={o.type} /> },
  { key: "title", header: "Issue", cell: (o) => <Link href={issueHref(o.issue_id, o.id)} className="text-[var(--link)] hover:underline" title={o.title}>{o.title}</Link> },
  { key: "msg", header: "Message", cell: (o) => <span title={o.message}>{o.message}</span> },
  { key: "source", header: "Source", width: "150px", cell: (o) => <span className="mono text-[12px]" title={o.source}>{o.source}</span> },
  { key: "route", header: "Route", width: "190px", cell: (o) => <span title={o.route ?? ""}>{o.route ?? ""}</span> },
  { key: "user", header: "User", width: "120px", cell: (o) => (o.user_id && o.username ? <Link href={userHref(o.user_id)} className="text-[var(--link)] hover:underline">{o.username}</Link> : <span className="text-[var(--muted)]">{o.username ?? ""}</span>) },
  { key: "status", header: "Status", width: "116px", cell: (o) => <StatusBadge status={o.status} /> },
  { key: "trace", header: "Trace", width: "130px", cell: (o) => <TraceId id={o.trace_id} /> },
];

/** The tail of incoming errors (GET /api/diagnostics/live, Server-Sent Events). Pausing closes the stream and resuming asks for everything after the last row. */
export function LiveTab() {
  const [rows, setRows] = useState<LiveOccurrence[]>([]);
  const [paused, setPaused] = useState(false);
  const [conn, setConn] = useState<Conn>("connecting");
  const lastId = useRef<number | null>(null);

  useEffect(() => {
    if (paused) return;
    let source: EventSource | null = null;
    let retry: number | undefined;
    let failures = 0;
    let lastHeard = Date.now();
    let stopped = false;

    const connect = () => {
      source?.close();
      lastHeard = Date.now();
      source = new EventSource(liveUrl(lastId.current));
      source.onopen = () => { failures = 0; lastHeard = Date.now(); setConn("live"); };
      source.addEventListener("occurrence", (e) => {
        lastHeard = Date.now();
        failures = 0;
        setConn("live");
        let o: LiveOccurrence;
        try { o = JSON.parse((e as MessageEvent<string>).data) as LiveOccurrence; } catch { return; }
        if (lastId.current === null || o.id > lastId.current) lastId.current = o.id;
        setRows((prev) => (prev.some((r) => r.id === o.id) ? prev : [o, ...prev].slice(0, MAX_ROWS)));
      });
      // The browser would retry by itself without `after`, so every drop is replaced by a connection that carries it.
      source.onerror = () => {
        if (stopped) return;
        source?.close();
        setConn("reconnecting");
        window.clearTimeout(retry);
        retry = window.setTimeout(connect, BACKOFF_MS[Math.min(failures++, BACKOFF_MS.length - 1)]);
      };
    };
    const watchdog = window.setInterval(() => { if (!stopped && Date.now() - lastHeard > SILENCE_MS) connect(); }, SILENCE_MS / 3);

    connect();
    return () => { stopped = true; window.clearInterval(watchdog); window.clearTimeout(retry); source?.close(); };
  }, [paused]);

  const c = CONN[paused ? "paused" : conn];
  return (
    <div>
      <div className="mb-3 flex flex-wrap items-center gap-2">
        <span role="status" className="inline-flex h-8 items-center gap-2 rounded-full border border-[var(--line)] bg-[var(--surface-1)] px-3 text-[13px]">
          <StatusDot tone={c.tone} className={c.tone === "ok" ? "animate-pulse" : undefined} />
          <span className="font-medium">{c.text}</span>
        </span>
        <Button icon={paused ? <Play /> : <Pause />} onClick={() => { setPaused(!paused); setConn("connecting"); }}>{paused ? "Resume" : "Pause"}</Button>
        <Button icon={<Trash2 />} disabled={rows.length === 0} onClick={() => setRows([])}>Clear</Button>
        <span className="ml-auto text-[12px] text-[var(--muted)] tnum">{rows.length} of the last {MAX_ROWS} shown</span>
        {rows.length >= MAX_ROWS && <Badge tone="warn">Older rows dropped</Badge>}
      </div>
      <Table columns={columns} rows={rows} rowKey={(o) => String(o.id)} minWidth={1150} maxHeight="calc(100vh - 280px)"
        empty={<p className="px-3 py-10 text-center text-[var(--muted)]">{paused ? "Paused. Resume to receive errors again, including any that arrived meanwhile." : "Waiting for errors. New ones appear here the moment they are recorded."}</p>} />
    </div>
  );
}
