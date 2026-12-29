// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Hourglass, OctagonAlert } from "lucide-react";
import { Badge, EmptyState, Table, type BadgeTone, type Column } from "@/components/shell";
import type { RecentError, SlowQuery } from "./types";
import { Card, CopyButton, fmtMs, fmtWhen } from "./ui";

const KIND_TONE: Record<RecentError["kind"], BadgeTone> = { http: "err", query: "warn", job: "info" };

function Id({ value, what }: { value: string | undefined; what: string }) {
  if (!value) return <span className="text-[var(--faint)]">none</span>;
  return (
    <span className="inline-flex items-center gap-1">
      <code className="font-mono text-[12px]" title={value}>{value.slice(0, 8)}</code>
      <CopyButton text={value} what={what} />
    </span>
  );
}

const ERROR_COLUMNS: Column<RecentError>[] = [
  { key: "kind", header: "Kind", width: "100px", cell: (e) => <Badge tone={KIND_TONE[e.kind] ?? "neutral"}>{e.kind === "http" && e.status ? `HTTP ${e.status}` : e.kind}</Badge> },
  { key: "ts", header: "Time", width: "110px", cell: (e) => fmtWhen(e.ts) },
  { key: "message", header: "Message", cell: (e) => <span className="block truncate" title={e.message}>{e.message}</span> },
  { key: "trace", header: "Trace id", width: "128px", cell: (e) => <Id value={e.trace_id} what="Trace id" /> },
  { key: "request", header: "Request id", width: "128px", cell: (e) => <Id value={e.request_id} what="Request id" /> },
];

export function RecentErrorsCard({ errors, loading }: { errors: RecentError[] | null; loading: boolean }) {
  return (
    <Card title="Recent errors" note="Server errors, failed statements and failed job runs. Use the trace id to find the matching log lines." icon={<OctagonAlert />} hue="rose">
      <Table columns={ERROR_COLUMNS} rows={errors ?? []} rowKey={(e, i) => `${e.ts}:${i}`} density="dense" maxHeight={340} loading={loading}
        empty={<EmptyState compact art="list" title="No errors recorded" description="Server errors, failed statements and failed job runs from the last day appear here." />} />
    </Card>
  );
}

const STATUS_TONE = (s: string): BadgeTone => (/^(FAILED|ERROR|CANCELED|CANCELLED)/i.test(s) ? "err" : /^(FINISHED|SUCCEEDED|SUCCESS)/i.test(s) ? "ok" : "neutral");

const SLOW_COLUMNS: Column<SlowQuery>[] = [
  { key: "duration", header: "Duration", width: "92px", align: "right", cell: (q) => <span className="font-medium">{fmtMs(q.duration_ms)}</span> },
  { key: "user", header: "User", width: "170px", cell: (q) => <span className="block truncate" title={q.user ?? undefined}>{q.user ?? "System"}</span> },
  { key: "engine", header: "Engine", width: "84px", cell: (q) => q.engine ?? "n/a" },
  { key: "status", header: "Status", width: "104px", cell: (q) => <Badge tone={STATUS_TONE(q.status)}>{q.status.toLowerCase()}</Badge> },
  { key: "started", header: "Started", width: "140px", cell: (q) => fmtWhen(q.started_at) },
  { key: "statement", header: "Statement", cell: (q) => (
    <span className="flex items-center gap-1">
      <code className="block min-w-0 flex-1 truncate font-mono text-[12px]" title={q.statement}>{q.statement.replace(/\s+/g, " ")}</code>
      <CopyButton text={q.statement} what="Statement" />
    </span>
  ) },
];

export function SlowQueriesCard({ queries, loading }: { queries: SlowQuery[] | null; loading: boolean }) {
  return (
    <Card title="Slowest statements, last 24 hours" note="The ten longest SQL statements. Statement text is shown to everyone who holds the metrics.read permission, so it can include literal values." icon={<Hourglass />} hue="amber">
      <Table columns={SLOW_COLUMNS} rows={queries ?? []} rowKey={(q) => q.id} density="dense" loading={loading}
        empty={<EmptyState compact art="search" title="No statements ran" description="SQL statements from the last 24 hours show up here, longest first." />} />
    </Card>
  );
}
