// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { Activity, Building2, ChevronDown, ChevronRight, CircleDollarSign, Cpu, RefreshCw, Search } from "lucide-react";
import { Fragment, useState, type ReactNode } from "react";
import { Page, Section } from "@/components/admin/SettingsShell";
import { ErrorBanner, Select, cx, rowCls, td, th, useFetch } from "@/components/admin/ui";
import { Badge, Button, EmptyState, IconButton, Skeleton } from "@/components/shell";
import { EnvDot } from "@/components/env/EnvDot";
import type { EnvColor } from "@/components/env/types";
import { StatCard } from "./StatCard";
import UsageCharts from "./UsageCharts";
import {
  NOT_RECORDED, PERIODS, PROVIDER_LABELS, fmtCost, fmtCount, fmtHours,
  type UsageDetail, type UsageItem, type UsageSummary,
} from "./UsageModel";

const num = "text-right tabular-nums";
const SKELETON_ROWS = 4;

function SkeletonRows({ cols }: { cols: number }) {
  return Array.from({ length: SKELETON_ROWS }, (_, i) => (
    <tr key={i}>{Array.from({ length: cols }, (_, c) => <td key={c} className={td}><Skeleton className="h-3" style={{ width: `${50 + ((i + c) % 4) * 12}%` }} /></td>)}</tr>
  ));
}

function Sub({ title, children }: { title: string; children: ReactNode }) {
  return (
    <div className="min-w-0 rounded-lg border border-[var(--line)] bg-[var(--surface-1)] p-3">
      <div className="mb-2 font-semibold">{title}</div>
      {children}
    </div>
  );
}

function Breakdown({ slug, days }: { slug: string; days: number }) {
  const { data, error, reload } = useFetch<UsageDetail>(`/api/account/usage/workspaces/${encodeURIComponent(slug)}?days=${days}`);
  if (error) return <ErrorBanner onRetry={reload}>{error}</ErrorBanner>;
  if (!data) return <div className="grid gap-2 py-2" role="status" aria-label="Loading"><Skeleton className="h-3 w-1/3" /><Skeleton className="h-3 w-1/2" /><Skeleton className="h-3 w-2/5" /></div>;
  return (
    <div className="grid gap-4 py-2">
      {data.unavailable.length > 0 && <ErrorBanner>These stores could not be read, so their figures are not recorded: {data.unavailable.join(", ")}.</ErrorBanner>}
      {data.notes.map((n) => <p key={n} className="text-[var(--muted)]">{n}</p>)}
      <div className="grid gap-4 lg:grid-cols-2">
        <Sub title="Warehouses">
          {data.warehouses.length === 0 ? <p className="text-[var(--muted)]">No warehouses in this workspace.</p> : (
            <table className="w-full table-fixed border-separate border-spacing-0">
              <thead><tr><th className={cx(th, "w-[32%]")}>Name</th><th className={cx(th, "w-[14%]")}>Size</th><th className={cx(th, "text-right")}>Uptime</th><th className={cx(th, "text-right")}>DBU hours</th><th className={cx(th, "text-right")}>Estimated cost</th></tr></thead>
              <tbody>
                {data.warehouses.map((w) => (
                  <tr key={w.id} className={rowCls}>
                    <td className={cx(td, "truncate")} title={w.name}>{w.name} <span className="text-[var(--muted)]">({w.type})</span></td><td className={td}>{w.size}</td>
                    <td className={cx(td, num)}>{fmtHours(w.hours)}</td><td className={cx(td, num)}>{w.dbu_hours.toLocaleString(undefined, { maximumFractionDigits: 2 })}</td><td className={cx(td, num)}>{fmtCost(w.estimated_cost)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </Sub>
        <Sub title="Serverless pools">
          {data.pools.length === 0 ? <p className="text-[var(--muted)]">No serverless pools in this workspace.</p> : (
            <table className="w-full table-fixed border-separate border-spacing-0">
              <thead><tr><th className={cx(th, "w-[28%]")}>Pool</th><th className={cx(th, "w-[22%]")}>Type</th><th className={cx(th, "text-right")}>Workers</th><th className={cx(th, "text-right")}>Uptime</th><th className={cx(th, "text-right")}>Estimated cost</th></tr></thead>
              <tbody>
                {data.pools.map((p) => (
                  <tr key={p.id} className={rowCls}>
                    <td className={cx(td, "truncate")} title={p.name}>{p.name}</td><td className={td}>{PROVIDER_LABELS[p.provider] ?? p.provider}</td>
                    <td className={cx(td, num)}>{p.workers}</td><td className={cx(td, num)}>{fmtHours(p.hours)}</td><td className={cx(td, num)}>{fmtCost(p.estimated_cost)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </Sub>
      </div>
      <p className="text-[var(--muted)]">
        Job runs: {fmtCount(data.job_runs)} ({fmtCount(data.failed_job_runs)} failed), {fmtHours(data.job_hours)} of run time. Job time is shown for information and is not added to compute hours.
      </p>
    </div>
  );
}

function WorkspaceRow({ it, days, open, onToggle }: { it: UsageItem; days: number; open: boolean; onToggle: () => void }) {
  return (
    <Fragment>
      <tr className={cx(rowCls, "align-top", open && "bg-[var(--zebra)]")}>
        <td className={td}>
          <span className="flex items-center gap-1">
            <IconButton size="sm" label={`${open ? "Hide" : "Show"} details for ${it.name}`} aria-expanded={open} icon={open ? <ChevronDown /> : <ChevronRight />} onClick={onToggle} />
            <EnvDot color={(it.color ?? "gray") as EnvColor} />
            <Link href={`/account/workspaces/${it.slug}`} className="truncate font-medium text-[var(--accent-text)] hover:underline">{it.name}</Link>
            {it.unavailable.length > 0 && <Badge tone="err">Partly unreadable</Badge>}
          </span>
        </td>
        <td className={td}><Badge tone={it.status === "running" ? "ok" : "neutral"} dot>{it.status === "running" ? "Running" : "Stopped"}</Badge></td>
        <td className={cx(td, num)}>{fmtCount(it.queries)}</td>
        <td className={cx(td, num)}>{fmtCount(it.failed_queries)}</td>
        <td className={cx(td, num)}>{fmtCount(it.users)}</td>
        <td className={cx(td, num)}>{fmtCount(it.job_runs)}</td>
        <td className={cx(td, num)}>{fmtHours(it.compute_hours)}</td>
        <td className={cx(td, num)}>{fmtCost(it.estimated_cost)}</td>
      </tr>
      {open && <tr className="border-b border-[var(--divider)]"><td colSpan={8} className="px-3 pb-4">{<Breakdown slug={it.slug} days={days} />}</td></tr>}
    </Fragment>
  );
}

export default function UsagePage() {
  const [days, setDays] = useState(30);
  const [open, setOpen] = useState<string | null>(null);
  const { data, error, reload } = useFetch<UsageSummary>(`/api/account/usage/summary?days=${days}`, 60000);
  const t = data?.totals;
  const columns = ["Workspace", "State", "Queries", "Failed", "Users", "Job runs", "Compute hours", "Estimated cost"];

  return (
    <Page title="Usage and cost" icon={<Activity />} iconHue="emerald"
      description="What each workspace ran over the period and what it would cost. Figures are read from each workspace's own records, so they are available while a workspace is stopped."
      right={(
        <>
          <Select label="Period" className="w-40" value={String(days)} onChange={(v) => { setDays(Number(v)); setOpen(null); }} options={PERIODS.map((d) => ({ value: String(d), label: `Last ${d} days` }))} />
          <Button icon={<RefreshCw />} onClick={reload}>Refresh</Button>
        </>
      )}>
      {error && <ErrorBanner onRetry={reload}>{error}</ErrorBanner>}
      {t && t.incomplete.length > 0 && (
        <ErrorBanner>Some records could not be read for: {t.incomplete.join(", ")}. Those figures show as not recorded and are left out of the totals.</ErrorBanner>
      )}
      <div className="mb-6 grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-4">
        <StatCard label="Queries run" icon={<Search />} hue="blue" value={t ? fmtCount(t.queries) : null} hint={t?.failed_queries ? `${t.failed_queries.toLocaleString()} failed` : undefined} />
        <StatCard label="Compute hours" icon={<Cpu />} hue="cyan" value={t ? fmtHours(t.compute_hours) : null} hint="Warehouses and pool workers" />
        <StatCard label="Estimated cost" icon={<CircleDollarSign />} hue="emerald" value={t ? fmtCost(t.estimated_cost) : null} hint="An estimate, not a bill" />
        <StatCard label="Active workspaces" icon={<Building2 />} hue="violet" value={t ? `${t.active_workspaces} of ${t.workspaces}` : null} hint="Ran a query, a job or compute" />
      </div>
      <UsageCharts items={data?.items ?? []} daily={data?.daily ?? []} cloud={data?.cloud ?? []} />
      <Section title="By workspace" icon={<Building2 />} hue="blue" bare>
        <div className="@container overflow-x-auto">
          <table className="w-full table-fixed border-separate border-spacing-0 text-[13px] @max-[820px]:[&_:is(th,td,col):nth-child(n+4):nth-child(-n+7)]:hidden">
            <colgroup><col /><col style={{ width: 112 }} /><col style={{ width: 96 }} /><col style={{ width: 84 }} /><col style={{ width: 84 }} /><col style={{ width: 96 }} /><col style={{ width: 136 }} /><col style={{ width: 136 }} /></colgroup>
            <thead>
              <tr>{columns.map((c, i) => <th key={c} className={cx(th, "sticky top-0 bg-[var(--bg)]", i >= 2 && "text-right")}>{c}</th>)}</tr>
            </thead>
            <tbody>
              {!data && !error && <SkeletonRows cols={columns.length} />}
              {data?.items.map((it) => <WorkspaceRow key={it.slug} it={it} days={days} open={open === it.slug} onToggle={() => setOpen(open === it.slug ? null : it.slug)} />)}
            </tbody>
          </table>
          {data && data.items.length === 0 && <EmptyState art="chart" title="No workspaces yet" description="Usage shows up here once the account has a workspace." />}
        </div>
      </Section>
      {data && (
        <section aria-label="About these figures" className="max-w-[860px] rounded-lg border border-[var(--line)] bg-[var(--surface-1)] p-4 text-[13px] text-[var(--muted)]">
          <p className="font-semibold text-[var(--text)]">These figures are estimates</p>
          <p className="mt-1">{data.rates.note}</p>
          <p className="mt-1">
            Compute hours come from the recorded start and stop times of warehouses and pool workers. Warehouse uptime is only recorded for the last {data.warehouse_history_days} days. A figure that
            the records cannot support shows as {NOT_RECORDED} instead of a guess. The period is counted in UTC days, today included.
          </p>
        </section>
      )}
    </Page>
  );
}
