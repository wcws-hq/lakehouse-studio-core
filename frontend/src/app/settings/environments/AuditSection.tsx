// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { RefreshCw } from "lucide-react";
import { ErrorBanner, fmtTime, useFetch } from "@/components/admin/ui";
import { Badge, Button, EmptyState, Table, type Column } from "@/components/shell";
import type { AuditEntry, Env } from "@/components/env/types";

function summary(details: unknown): string {
  if (details === null || details === undefined || details === "") return "";
  return typeof details === "string" ? details : JSON.stringify(details);
}

const OK = new Set(["success", "ok"]);
const BAD = new Set(["denied", "failed"]);

/** Lifecycle, settings and promotion events of one environment. */
export function AuditSection({ env }: { env: Env }) {
  const { data, error, reload } = useFetch<{ items: AuditEntry[] }>(`/api/environments/audit?slug=${encodeURIComponent(env.slug)}&limit=200`);
  const columns: Column<AuditEntry>[] = [
    { key: "ts", header: "Time", width: "190px", cell: (a) => <span className="text-[var(--muted)]">{fmtTime(a.ts)}</span> },
    { key: "actor", header: "Actor", width: "20%", cell: (a) => a.actor },
    { key: "action", header: "Action", width: "18%", cell: (a) => <span className="font-medium">{a.action}</span> },
    { key: "details", header: "Details", cell: (a) => <span className="mono text-[12px] text-[var(--muted)]" title={summary(a.details)}>{summary(a.details)}</span> },
    { key: "outcome", header: "Outcome", width: "110px", cell: (a) => <Badge tone={OK.has(a.outcome) ? "ok" : BAD.has(a.outcome) ? "err" : "neutral"}>{a.outcome}</Badge> },
  ];
  if (error) return <ErrorBanner>{error}</ErrorBanner>;
  return (
    <div>
      <div className="mb-3 flex justify-end"><Button icon={<RefreshCw />} onClick={reload}>Refresh</Button></div>
      <Table columns={columns} rows={data?.items ?? []} rowKey={(a) => a.id} loading={!data}
        empty={<EmptyState art="list" title="No events yet" description={<>Nothing has been recorded for {env.name}. Lifecycle changes, settings edits and promotions appear here.</>} />} />
    </div>
  );
}
