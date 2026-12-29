// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { ChevronDown, ChevronRight, CircleCheck, RotateCcw } from "lucide-react";
import Link from "next/link";
import { useId, useState } from "react";
import { Badge, Button, EmptyState, Skeleton, toast } from "@/components/shell";
import { MANAGE_HINT, PAGE_SIZE, dx, qs, useBusy, useDx, userHref, issueHref, type DiagAccess } from "./api";
import { BreadcrumbTimeline } from "./Breadcrumbs";
import type { Paged, Report, ReportStatus } from "./types";
import { CountChip, FilterBar, GatedButton, ListPager, LoadError, TraceId, When } from "./ui";

function ReportCard({ report, access, onChanged }: { report: Report; access: DiagAccess; onChanged: () => void }) {
  const [open, setOpen] = useState(false);
  const { busy, run } = useBusy();
  const panel = useId();
  const next: ReportStatus = report.status === "new" ? "closed" : "new";
  const change = () => run(async () => {
    await dx.patchReport(report.id, next);
    toast.success(next === "closed" ? "Report closed" : "Report reopened");
    onChanged();
  });
  return (
    <li className="rounded-lg border border-[var(--line)] bg-[var(--surface-1)] p-3 shadow-[var(--shadow-card)]">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1.5 text-[13px]">
        <Badge tone={report.status === "new" ? "info" : "neutral"} dot>{report.status === "new" ? "New" : "Closed"}</Badge>
        <When iso={report.ts} className="text-[var(--muted)]" />
        {report.username && report.user_id
          ? (access.users ? <Link href={userHref(report.user_id)} className="text-[var(--link)] hover:underline">{report.username}</Link> : <span>{report.username}</span>)
          : <span className="text-[var(--muted)]">unknown person</span>}
        {report.route && <span className="mono text-[12px] text-[var(--muted)]">{report.route}</span>}
        {report.release && <span className="text-[12px] text-[var(--muted)]">release {report.release}</span>}
        <span className="ml-auto flex flex-wrap items-center gap-2">
          {report.trace_id && <TraceId id={report.trace_id} />}
          {report.issue_id !== null && <Link href={issueHref(report.issue_id)} className="text-[var(--link)] hover:underline">Issue {report.issue_id}</Link>}
          <GatedButton allowed={access.manage} hint={MANAGE_HINT}>
            <Button size="sm" icon={next === "closed" ? <CircleCheck /> : <RotateCcw />} loading={busy} disabled={!access.manage} onClick={() => void change()}>{next === "closed" ? "Mark closed" : "Reopen"}</Button>
          </GatedButton>
        </span>
      </div>
      <p className={open ? "mt-2 whitespace-pre-wrap break-words text-[13px]" : "mt-2 line-clamp-2 break-words text-[13px]"}>{report.message || <span className="text-[var(--muted)]">No message was written.</span>}</p>
      <button type="button" aria-expanded={open} aria-controls={panel} onClick={() => setOpen(!open)} className="mt-2 inline-flex items-center gap-1 text-[12px] text-[var(--link)] hover:underline">
        {open ? <ChevronDown size={14} /> : <ChevronRight size={14} />}{open ? "Hide details" : `Show details (${report.breadcrumbs.length} steps)`}
      </button>
      <div id={panel} hidden={!open} className="mt-2">
        {open && <BreadcrumbTimeline items={report.breadcrumbs} />}
      </div>
    </li>
  );
}

/** Messages people sent with "Report a problem", newest first. */
export function ReportsTab({ access }: { access: DiagAccess }) {
  const [status, setStatus] = useState<ReportStatus | "">("");
  const [paging, setPaging] = useState({ key: "", offset: 0 });
  const offset = paging.key === status ? paging.offset : 0;
  const list = useDx<Paged<Report>>(`/reports${qs({ status, limit: PAGE_SIZE, offset })}`);
  const { data, error } = list;

  return (
    <div>
      <FilterBar>
        <CountChip label="All" selected={status === ""} onClick={() => setStatus("")} />
        <CountChip label="new" selected={status === "new"} onClick={() => setStatus("new")} />
        <CountChip label="closed" selected={status === "closed"} onClick={() => setStatus("closed")} />
      </FilterBar>
      {error && !data ? <LoadError error={error} onRetry={list.refresh} what="reports" />
        : !data ? <div role="status" aria-label="Loading reports" className="space-y-3"><Skeleton className="h-20 rounded-lg" /><Skeleton className="h-20 rounded-lg" /></div>
        : data.items.length === 0 ? <EmptyState compact title={status ? `No ${status} reports` : "No reports yet"} description="People send these with Report a problem in the app. Each one keeps the steps that led up to it." />
        : (
          <div className={list.fetching ? "opacity-70 transition-opacity" : undefined}>
            <ul className="space-y-3">{data.items.map((r) => <ReportCard key={r.id} report={r} access={access} onChanged={list.refresh} />)}</ul>
            <ListPager total={data.total} offset={offset} onOffset={(o) => setPaging({ key: status, offset: o })} label="reports" />
          </div>
        )}
    </div>
  );
}
