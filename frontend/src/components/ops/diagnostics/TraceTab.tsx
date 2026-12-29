// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Search as SearchIcon } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState, type FormEvent } from "react";
import { Badge, Button, EmptyState, Input, Skeleton, Table, type Column } from "@/components/shell";
import { CopyButton, fmtMs } from "@/components/ops/dashboard/ui";
import { TRACE_ID_SHAPE, issueHref, traceHref, useDx, userHref } from "./api";
import type { ActivityRow, AuditRow, Trace, TraceOccurrence, TraceRun } from "./types";
import { LoadError, Section, StatusCode, When } from "./ui";

const requestCols: Column<ActivityRow>[] = [
  { key: "ts", header: "Time", width: "124px", cell: (r) => <When iso={r.ts} /> },
  { key: "method", header: "Method", width: "76px", cell: (r) => <span className="mono text-[12px]">{r.method}</span> },
  { key: "route", header: "Route", cell: (r) => <span title={r.route}>{r.route}</span> },
  { key: "status", header: "Status", width: "80px", cell: (r) => <StatusCode status={r.status} /> },
  { key: "ms", header: "Time taken", width: "92px", align: "right", cell: (r) => <span className="tnum">{fmtMs(r.latency_ms)}</span> },
  { key: "user", header: "User", width: "130px", cell: (r) => (r.user_id && r.username ? <Link href={userHref(r.user_id)} className="text-[var(--link)] hover:underline">{r.username}</Link> : <span className="text-[var(--muted)]">{r.username ?? ""}</span>) },
  { key: "denied", header: "", width: "120px", cell: (r) => (r.scope_denied ? <Badge tone="warn">scope denied</Badge> : null) },
];
const errorCols: Column<TraceOccurrence>[] = [
  { key: "ts", header: "Time", width: "124px", cell: (o) => <When iso={o.ts} /> },
  { key: "issue", header: "Issue", cell: (o) => <Link href={issueHref(o.issue_id, o.id)} className="text-[var(--link)] hover:underline" title={o.title}>{o.title}</Link> },
  { key: "msg", header: "Message", cell: (o) => <span title={o.message}>{o.message}</span> },
  { key: "route", header: "Route", width: "200px", cell: (o) => <span title={o.route ?? ""}>{o.method ? `${o.method} ` : ""}{o.route ?? ""}</span> },
];
const auditCols: Column<AuditRow>[] = [
  { key: "ts", header: "Time", width: "124px", cell: (a) => <When iso={a.ts} /> },
  { key: "actor", header: "Actor", width: "140px", cell: (a) => a.actor ?? "" },
  { key: "action", header: "Action", cell: (a) => <span className="mono text-[12px]">{a.action}</span> },
  { key: "target", header: "Target", cell: (a) => <span title={`${a.target_type ?? ""} ${a.target_id ?? ""}`}>{a.target_name ?? a.target_id ?? ""}</span> },
  { key: "outcome", header: "Outcome", width: "96px", cell: (a) => (a.outcome ? <Badge tone={a.outcome === "success" ? "ok" : "err"}>{a.outcome}</Badge> : null) },
];

function RunLink({ run }: { run: TraceRun }) {
  return (
    <li className="flex flex-wrap items-center gap-2 py-1.5">
      <Badge tone="violet">{run.kind.replace(/_/g, " ")}</Badge>
      <Link href={run.link} className="text-[var(--link)] hover:underline">{run.name ?? run.id}</Link>
      <Badge tone={run.status === "success" || run.status === "succeeded" ? "ok" : run.status === "failed" || run.status === "error" ? "err" : "neutral"}>{run.status}</Badge>
      {run.started_at && <span className="text-[12px] text-[var(--muted)]">started <When iso={run.started_at} /></span>}
    </li>
  );
}

/** What the server recorded for one X-Trace-Id or X-Request-Id: requests, errors, audit rows, background runs and log lines. */
export function TraceView({ id }: { id: string }) {
  const trace = useDx<Trace>(`/trace/${encodeURIComponent(id)}`);
  const { data, error } = trace;
  if (error && !data) return <LoadError error={error} onRetry={trace.refresh} what="the trace" />;
  if (!data) return <div role="status" aria-label="Loading trace" className="space-y-3"><Skeleton className="h-24 rounded-lg" /><Skeleton className="h-24 rounded-lg" /></div>;
  const none = data.requests.length + data.occurrences.length + data.audit.length + data.runs.length + data.logs.length === 0;
  if (none) {
    return <EmptyState compact title="Nothing recorded for this ID" description="No request, error, audit row or run carries it. It may be older than the retention period, or activity capture may have been off." />;
  }
  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-[13px]">
        <span className="inline-flex items-center gap-1 text-[var(--muted)]">Trace <span className="mono text-[12px] text-[var(--text)]">{data.trace_id}</span><CopyButton text={data.trace_id} what="Trace ID" label="Copy trace ID" /></span>
        {data.request_id && <span className="inline-flex items-center gap-1 text-[var(--muted)]">Request <span className="mono text-[12px] text-[var(--text)]">{data.request_id}</span><CopyButton text={data.request_id} what="Request ID" label="Copy request ID" /></span>}
      </div>
      <Section title="Requests" note={`${data.requests.length} recorded`}>
        <Table columns={requestCols} rows={data.requests} rowKey={(r) => String(r.id)} minWidth={720} empty={<p className="px-3 py-4 text-[var(--muted)]">No request rows carry this ID.</p>} />
      </Section>
      <Section title="Errors" note="Occurrences recorded during this trace.">
        <Table columns={errorCols} rows={data.occurrences} rowKey={(o) => String(o.id)} minWidth={720} empty={<p className="px-3 py-4 text-[var(--muted)]">No errors were recorded for this trace.</p>} />
      </Section>
      <Section title="Audit">
        <Table columns={auditCols} rows={data.audit} rowKey={(a) => String(a.id)} minWidth={640} empty={<p className="px-3 py-4 text-[var(--muted)]">No audit rows share this trace.</p>} />
      </Section>
      <Section title="Related background runs">
        {data.runs.length === 0 ? <p className="text-[var(--muted)]">No job or ingestion run is linked to this trace.</p> : <ul className="divide-y divide-[var(--divider)]">{data.runs.map((r) => <RunLink key={`${r.kind}:${r.id}`} run={r} />)}</ul>}
      </Section>
      <Section title="Log lines" note="Scrubbed server log lines that carry this trace ID.">
        {data.logs.length === 0 ? <p className="text-[var(--muted)]">No log lines were kept for this trace.</p> : (
          <>
            <pre tabIndex={0} aria-label="Log lines" className="mono max-h-[360px] overflow-auto whitespace-pre-wrap break-all rounded-md border border-[var(--line)] bg-[var(--surface-2)] p-3 text-[12px] leading-relaxed">{data.logs.map((l) => l.line).join("\n")}</pre>
            {data.truncated && <p className="mt-2 text-[12px] text-[var(--warn)]">The log is cut at 200 lines or 64 KB. Use the server logs for the rest.</p>}
          </>
        )}
      </Section>
    </div>
  );
}

export function TraceTab({ initialId }: { initialId: string }) {
  const router = useRouter();
  const [text, setText] = useState(initialId);
  const value = text.trim();
  const invalid = value !== "" && !TRACE_ID_SHAPE.test(value);
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (value && !invalid) router.replace(traceHref(value), { scroll: false });
  };
  return (
    <div className="space-y-4">
      <form onSubmit={submit} className="flex flex-wrap items-start gap-2">
        <div className="min-w-0 flex-1 basis-72">
          <Input value={text} onChange={(e) => setText(e.target.value)} invalid={invalid} aria-label="Trace ID or request ID" aria-invalid={invalid} placeholder="Paste an X-Trace-Id or X-Request-Id" wrapperClassName="w-full" className="mono" spellCheck={false} autoComplete="off" />
          {invalid && <p role="alert" className="mt-1 text-[12px] text-[var(--err)]">An ID is 8 to 64 letters, digits, dots, dashes or underscores.</p>}
        </div>
        <Button type="submit" variant="primary" icon={<SearchIcon />} disabled={!value || invalid || value === initialId}>Look up</Button>
      </form>
      {initialId && TRACE_ID_SHAPE.test(initialId)
        ? <TraceView id={initialId} />
        : <EmptyState compact title="Look up a trace" description="Every API reply carries an X-Trace-Id header, and error toasts have a Copy trace ID button. Paste one to see the requests, errors, audit rows and logs behind it." />}
    </div>
  );
}
