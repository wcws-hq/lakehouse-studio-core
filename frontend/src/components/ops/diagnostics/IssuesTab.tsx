// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Ban, CircleCheck, RotateCcw, X } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState, type ReactNode } from "react";
import { Check, ConfirmDialog, Search, useFetch } from "@/components/admin/ui";
import type { Environments } from "@/components/ops/dashboard/types";
import { Badge, Button, Select, Table, toast, type Column, type SortState } from "@/components/shell";
import { MANAGE_HINT, PAGE_SIZE, dx, isoAgo, issueHref, qs, useDebounced, useDx, type DiagAccess } from "./api";
import type { BulkAction, Issue, IssueList, IssueStatus, IssueType } from "./types";
import { CountChip, FilterBar, GatedButton, ListPager, LoadError, Sparkline, STATUS_ORDER, StatusBadge, TYPE_ORDER, TypeBadge, When } from "./ui";
import { UserPicker } from "./UserPicker";

const WINDOWS = [
  { value: "", label: "Any time", ms: 0 },
  { value: "1h", label: "Last hour", ms: 3_600_000 },
  { value: "24h", label: "Last 24 hours", ms: 86_400_000 },
  { value: "7d", label: "Last 7 days", ms: 7 * 86_400_000 },
  { value: "30d", label: "Last 30 days", ms: 30 * 86_400_000 },
];
const SORTS: Record<string, true> = { last_seen: true, first_seen: true, count: true, users: true };
const BULK_MAX = 200;
const BULK: Record<BulkAction, { label: string; verb: string; icon: ReactNode }> = {
  resolve: { label: "Resolve", verb: "Resolve", icon: <CircleCheck /> },
  ignore: { label: "Ignore", verb: "Ignore", icon: <Ban /> },
  reopen: { label: "Reopen", verb: "Reopen", icon: <RotateCcw /> },
};

export function IssuesTab({ access }: { access: DiagAccess }) {
  const router = useRouter();
  const [statuses, setStatuses] = useState<IssueStatus[]>([]);
  const [types, setTypes] = useState<IssueType[]>([]);
  const [environment, setEnvironment] = useState("");
  const [windowKey, setWindowKey] = useState("");
  const [since, setSince] = useState("");
  const [q, setQ] = useState("");
  const [route, setRoute] = useState("");
  const [release, setRelease] = useState("");
  const [user, setUser] = useState<{ id: string; username: string } | null>(null);
  const [sort, setSort] = useState<SortState>({ key: "last_seen", dir: "desc" });
  const [paging, setPaging] = useState({ key: "", offset: 0 });
  const [picked, setPicked] = useState({ key: "", ids: [] as number[] });
  const [confirm, setConfirm] = useState<BulkAction | null>(null);
  const envs = useFetch<Environments>("/api/environments");
  const dq = useDebounced(q);
  const droute = useDebounced(route);
  const drelease = useDebounced(release);

  const filterKey = JSON.stringify([statuses, types, environment, since, dq, droute, drelease, user?.id, sort]);
  const offset = paging.key === filterKey ? paging.offset : 0;
  const ids = picked.key === filterKey ? picked.ids : [];
  const list = useDx<IssueList>(`/issues${qs({
    status: statuses.join(","), type: types.join(","), environment, release: drelease.trim(), user: user?.id, route: droute.trim(), q: dq.trim(),
    since, sort: sort.key in SORTS ? sort.key : "last_seen", order: sort.dir, limit: PAGE_SIZE, offset,
  })}`);
  const { data, error } = list;
  const rows = data?.items ?? [];
  const toggle = <T,>(set: T[], v: T) => (set.includes(v) ? set.filter((x) => x !== v) : [...set, v]);
  const pickAll = rows.length > 0 && rows.every((r) => ids.includes(r.id));
  const setIds = (next: number[]) => setPicked({ key: filterKey, ids: next.slice(0, BULK_MAX) });
  const filtered = statuses.length + types.length > 0 || environment || since || dq || droute || drelease || user;

  const columns: Column<Issue>[] = [
    {
      key: "select", width: "40px",
      header: <Check checked={pickAll} onChange={(v) => setIds(v ? [...new Set([...ids, ...rows.map((r) => r.id)])] : ids.filter((i) => !rows.some((r) => r.id === i)))}><span className="sr-only">Select all issues on this page</span></Check>,
      cell: (i) => <span onClick={(e) => e.stopPropagation()} onKeyDown={(e) => e.stopPropagation()}><Check checked={ids.includes(i.id)} onChange={() => setIds(toggle(ids, i.id))}><span className="sr-only">Select {i.short_id}</span></Check></span>,
    },
    {
      key: "title", header: "Issue", cell: (i) => (
        <div className="min-w-0 leading-tight">
          <Link href={issueHref(i.id)} className="block truncate text-[var(--link)] hover:underline" title={i.title} onClick={(e) => e.stopPropagation()}>
            <span className="mono mr-1.5 text-[12px] text-[var(--muted)]">{i.short_id}</span>{i.title}
          </Link>
          <span className="block truncate text-[12px] text-[var(--muted)]" title={`${i.culprit} (${i.source})`}>{i.culprit} <span className="text-[var(--faint)]">{i.source}</span></span>
        </div>
      ),
    },
    { key: "type", header: "Type", width: "96px", cell: (i) => <TypeBadge type={i.type} /> },
    { key: "status", header: "Status", width: "116px", cell: (i) => <StatusBadge status={i.status} /> },
    { key: "count", header: "Events", width: "84px", align: "right", sortable: true, cell: (i) => <span className="tnum">{i.count.toLocaleString()}</span> },
    { key: "users", header: "Users", width: "76px", align: "right", sortable: true, cell: (i) => <span className="tnum">{i.users.toLocaleString()}</span> },
    { key: "last_seen", header: "Last seen", width: "124px", sortable: true, cell: (i) => <When iso={i.last_seen} /> },
    { key: "first_seen", header: "First seen", width: "124px", sortable: true, cell: (i) => <When iso={i.first_seen} /> },
    { key: "trend", header: "24 h", width: "112px", cell: (i) => <Sparkline values={i.trend} /> },
  ];

  const confirmBody = confirm && (
    <p>{BULK[confirm].verb} {ids.length} {ids.length === 1 ? "issue" : "issues"}? {confirm === "reopen" ? "They go back to ongoing." : confirm === "ignore" ? "Ignored issues stay recorded but no longer raise alerts." : "A resolved issue that happens again becomes regressed and alerts again."}</p>
  );

  return (
    <div>
      <FilterBar>
        {STATUS_ORDER.map((s) => <CountChip key={s} label={s} count={data?.counts[s]} selected={statuses.includes(s)} onClick={() => setStatuses(toggle(statuses, s))} />)}
      </FilterBar>
      <FilterBar>
        {TYPE_ORDER.map((t) => <CountChip key={t} label={t} selected={types.includes(t)} onClick={() => setTypes(toggle(types, t))} />)}
        <Select aria-label="Environment" value={environment} onChange={setEnvironment} options={[{ value: "", label: "All environments" }, ...(envs.data?.items ?? []).map((e) => ({ value: e.slug, label: e.name }))]} />
        <Select aria-label="Time window" value={windowKey} onChange={(v) => { setWindowKey(v); const w = WINDOWS.find((x) => x.value === v); setSince(w && w.ms > 0 ? isoAgo(w.ms) : ""); }} options={WINDOWS} />
        <Search value={release} onChange={setRelease} placeholder="Release" className="w-[140px]" />
        <Search value={route} onChange={setRoute} placeholder="Route or culprit" className="w-[180px]" />
        <Search value={q} onChange={setQ} placeholder="Search title, culprit, message" className="w-full sm:w-[260px]" />
        {access.users && (user
          ? <Badge tone="info" className="h-8 pl-3 pr-1.5">User {user.username}<button type="button" aria-label="Clear user filter" onClick={() => setUser(null)} className="ml-1 flex rounded p-0.5 hover:bg-[var(--hover)]"><X size={12} /></button></Badge>
          : <UserPicker label="Filter by user" placeholder="Filter by user" className="w-[200px]" onPick={(u) => setUser({ id: u.id, username: u.username })} />)}
        {filtered && <Button variant="ghost" size="sm" onClick={() => { setStatuses([]); setTypes([]); setEnvironment(""); setWindowKey(""); setSince(""); setQ(""); setRoute(""); setRelease(""); setUser(null); }}>Clear filters</Button>}
      </FilterBar>

      {ids.length > 0 && (
        <div role="region" aria-label="Bulk actions" className="mb-3 flex flex-wrap items-center gap-2 rounded-lg border border-[var(--accent-line)] bg-[var(--accent-bg)] px-3 py-2">
          <span className="text-[13px] font-medium">{ids.length} selected{ids.length >= BULK_MAX ? ` (limit ${BULK_MAX})` : ""}</span>
          <GatedButton allowed={access.manage} hint={MANAGE_HINT}>
            <span className="flex flex-wrap gap-2">
              {(Object.keys(BULK) as BulkAction[]).map((a) => <Button key={a} size="sm" icon={BULK[a].icon} disabled={!access.manage} onClick={() => setConfirm(a)}>{BULK[a].label}</Button>)}
            </span>
          </GatedButton>
          <Button variant="ghost" size="sm" onClick={() => setIds([])}>Clear selection</Button>
        </div>
      )}

      {error && !data ? <LoadError error={error} onRetry={list.refresh} what="issues" /> : (
        <div className={list.fetching && data ? "opacity-70 transition-opacity" : undefined} aria-busy={list.fetching}>
          {error && data && <p role="alert" className="mb-2 text-[13px] text-[var(--warn)]">The last read failed: {error.message}. Showing the previous list.</p>}
          <Table columns={columns} rows={rows} rowKey={(i) => String(i.id)} loading={!data} minWidth={980} sort={sort} onSort={setSort} onRowClick={(i) => router.push(issueHref(i.id))}
            empty={<p className="px-3 py-10 text-center text-[var(--muted)]">{filtered ? "No issues match these filters." : "No issues recorded yet. Errors from the browser, the API and background work appear here."}</p>} />
          <ListPager total={data?.total ?? 0} offset={offset} onOffset={(o) => setPaging({ key: filterKey, offset: o })} label="issues" />
        </div>
      )}

      {confirm && (
        <ConfirmDialog title={`${BULK[confirm].verb} ${ids.length} ${ids.length === 1 ? "issue" : "issues"}`} body={confirmBody} confirmLabel={BULK[confirm].verb} danger={confirm === "ignore"}
          onClose={() => setConfirm(null)}
          onConfirm={async () => {
            const r = await dx.bulk(ids, confirm);
            toast.success(`${r.updated} ${r.updated === 1 ? "issue" : "issues"} updated`);
            setIds([]);
            list.refresh();
          }} />
      )}
    </div>
  );
}
