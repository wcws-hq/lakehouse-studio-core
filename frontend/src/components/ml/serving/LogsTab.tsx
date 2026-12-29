// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useMemo, useRef, useState } from "react";
import { RefreshCw } from "lucide-react";
import { api } from "@/app/lib";
import { formatDate } from "@/components/workspace/ui";
import { Badge, Button, Dialog, IconButton, SearchInput, Select, Table, toast, type Column } from "@/components/shell";
import { ButtonGroup, CodeBlock, EmptyState, ErrorBox, useFetch } from "../ui";
import type { RequestLog } from "./types";

type View = "service" | "requests";
type Outcome = "all" | "success" | "error";
const OUTCOMES: { value: Outcome; label: string }[] = [{ value: "all", label: "All statuses" }, { value: "success", label: "Succeeded" }, { value: "error", label: "Failed" }];

/** Text color of a service log line by severity. Lines are rendered as text, never as HTML. */
function lineTone(line: string): string | undefined {
  if (/\b(ERROR|CRITICAL|FATAL|Traceback)\b|Exception\b/.test(line)) return "text-[var(--err)]";
  if (/\bWARN(ING)?\b/.test(line)) return "text-[var(--warn)]";
  if (/\bDEBUG\b/.test(line)) return "text-[var(--faint)]";
  return undefined;
}

function StatusBadge({ status }: { status: number }) {
  return <Badge tone={status < 400 ? "ok" : "err"}>{status}</Badge>;
}

function ServiceLogs({ name }: { name: string }) {
  const [follow, setFollow] = useState(true);
  const [filter, setFilter] = useState("");
  const box = useRef<HTMLPreElement>(null);
  const { data, error, reload } = useFetch<{ logs: string }>(`/api/serving/${encodeURIComponent(name)}/logs?lines=500`, 3000);
  const lines = useMemo(() => {
    const all = (data?.logs ?? "").split("\n");
    const needle = filter.trim().toLowerCase();
    return needle ? all.filter((l) => l.toLowerCase().includes(needle)) : all;
  }, [data, filter]);

  useEffect(() => {
    if (follow && box.current) box.current.scrollTop = box.current.scrollHeight;
  }, [lines, follow]);

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center gap-3">
        <SearchInput value={filter} onValueChange={setFilter} placeholder="Filter log lines" wrapperClassName="w-[320px] max-w-full" />
        <label className="flex cursor-pointer items-center gap-2"><input type="checkbox" checked={follow} onChange={(e) => setFollow(e.target.checked)} className="size-4 accent-[var(--accent)]" />Auto-scroll</label>
        <IconButton label="Refresh" icon={<RefreshCw />} onClick={reload} />
        <span className="text-[12px] text-[var(--muted)]">Last 500 lines of the model server output, refreshed every 3 seconds</span>
      </div>
      {error && <ErrorBox>{error}</ErrorBox>}
      <pre ref={box} aria-label="Service logs" className="mono h-[520px] overflow-auto whitespace-pre-wrap break-all rounded-lg border border-[var(--line)] bg-[var(--surface-1)] p-3 text-xs leading-relaxed">
        {data
          ? (data.logs
            ? (lines.some((l) => l) ? lines.map((l, i) => <span key={i} className={lineTone(l)}>{l}{"\n"}</span>) : "No log lines match the filter.")
            : "No log output yet. The model server writes here when it starts.")
          : "Loading..."}
      </pre>
    </div>
  );
}

function RequestLogs({ name }: { name: string }) {
  const [text, setText] = useState("");
  const [q, setQ] = useState("");
  const [outcome, setOutcome] = useState<Outcome>("all");
  const [tail, setTail] = useState<{ items: RequestLog[]; hasMore: boolean } | null>(null);
  const [loadingMore, setLoadingMore] = useState(false);
  const [open, setOpen] = useState<RequestLog | null>(null);
  useEffect(() => {
    const t = setTimeout(() => { setQ(text.trim()); setTail(null); }, 250);
    return () => clearTimeout(t);
  }, [text]);

  const query = `outcome=${outcome}${q ? `&q=${encodeURIComponent(q)}` : ""}`;
  const base = `/api/serving/${encodeURIComponent(name)}/requests`;
  const { data, error, reload } = useFetch<{ items: RequestLog[]; has_more: boolean }>(`${base}?${query}&limit=50`, 5000);
  const first = data?.items ?? [];
  const rows = [...first, ...(tail?.items ?? [])];
  const hasMore = tail ? tail.hasMore : !!data?.has_more;

  async function more() {
    setLoadingMore(true);
    try {
      const page = await api<{ items: RequestLog[]; has_more: boolean }>(`${base}?${query}&limit=50&before=${rows[rows.length - 1].id}`);
      setTail({ items: [...(tail?.items ?? []), ...page.items], hasMore: page.has_more });
    } catch (e) { toast.error(e); } finally { setLoadingMore(false); }
  }

  const columns: Column<RequestLog>[] = [
    { key: "ts", header: "Time", width: "170px", cell: (r) => formatDate(r.ts) },
    { key: "status", header: "Status", width: "80px", cell: (r) => <StatusBadge status={r.status} /> },
    { key: "latency", header: "Latency", width: "100px", cell: (r) => `${r.latency_ms.toFixed(r.latency_ms < 10 ? 1 : 0)} ms` },
    { key: "requester", header: "Requester", width: "180px", cell: (r) => r.requester ?? "-" },
    { key: "request", header: "Request", cell: (r) => <span className="mono text-xs" title={r.request_preview ?? undefined}>{r.request_preview ?? ""}</span> },
    { key: "size", header: "Size", width: "130px", cell: (r) => `${r.request_bytes} / ${r.response_bytes} B` },
  ];

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center gap-2">
        <SearchInput value={text} onValueChange={setText} placeholder="Search requests, responses, users and errors" wrapperClassName="w-[420px] max-w-full" />
        <Select value={outcome} onChange={(v) => { setOutcome(v); setTail(null); }} options={OUTCOMES} className="w-[160px]" aria-label="Status" />
        <IconButton label="Refresh" icon={<RefreshCw />} onClick={reload} />
      </div>
      <Table columns={columns} rows={rows} rowKey={(r) => String(r.id)} onRowClick={setOpen} loading={!data && !error} error={error}
        empty={<EmptyState compact art={q || outcome !== "all" ? "search" : "list"} title="No requests found" description={q || outcome !== "all" ? "No logged request matches the search." : "Requests sent to this endpoint appear here once it has served them. Query the endpoint from the Use menu."} />} />
      {hasMore && <div className="flex justify-center"><Button onClick={more} loading={loadingMore}>Load more</Button></div>}
      {open && (
        <Dialog title={`Request ${open.id}`} onClose={() => setOpen(null)} width={720}>
          <div className="space-y-3 pb-2">
            <div className="flex flex-wrap items-center gap-x-5 gap-y-1 text-[var(--muted)]">
              <span>{formatDate(open.ts)}</span><span className="inline-flex items-center gap-1.5"><StatusBadge status={open.status} />HTTP</span>
              <span>{open.latency_ms.toFixed(1)} ms</span><span>{open.requester ?? "unknown requester"}</span>
            </div>
            {open.error && <ErrorBox><span className="whitespace-pre-wrap">{open.error}</span></ErrorBox>}
            <div><div className="mb-1 font-semibold">Request ({open.request_bytes} bytes)</div><CodeBlock maxHeight={220}>{open.request_preview ?? ""}</CodeBlock></div>
            <div><div className="mb-1 font-semibold">Response ({open.response_bytes} bytes)</div><CodeBlock maxHeight={220}>{open.response_preview ?? ""}</CodeBlock></div>
            {(open.request_bytes > 2000 || open.response_bytes > 2000) && <div className="text-[12px] text-[var(--muted)]">Payloads are stored up to 2000 characters.</div>}
          </div>
        </Dialog>
      )}
    </div>
  );
}

export function LogsTab({ name }: { name: string }) {
  const [view, setView] = useState<View>("service");
  return (
    <div className="space-y-4">
      <ButtonGroup value={view} onChange={setView} options={[{ value: "service", label: "Service logs" }, { value: "requests", label: "Request logs" }]} />
      {view === "service" ? <ServiceLogs name={name} /> : <RequestLogs name={name} />}
    </div>
  );
}
