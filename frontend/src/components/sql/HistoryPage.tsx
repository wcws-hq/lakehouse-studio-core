// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useRef, useState } from "react";
import { Check, ChevronDown, ChevronRight, CalendarClock, History as HistoryIcon, RefreshCw, Sparkles, User } from "lucide-react";
import { api } from "@/app/lib";
import { useAuth } from "@/components/auth/session";
import { Badge, Button, Dialog, EmptyState, IconButton, Input, Menu, Page, PageHeader, Popover, Select, SearchInput, Table, cx, type Column, type MenuEntry } from "@/components/shell";
import { FeedbackLink } from "@/components/ml/FeedbackLink";
import { formatDuration } from "./format";
import { ColumnMenu, LoadError, OwnerCell, CHECK, TableMinWidth } from "./lists/ListParts";
import { MultiSelect, filterTrigger } from "./lists/MultiSelect";
import LockedContent, { EncryptedLabel } from "@/components/ai-governance/LockedContent";
import { StatementPanel } from "./lists/StatementPanel";
import type { HistoryFacets } from "./lists/types";
import { usePersisted } from "./lists/usePersisted";
import type { HistoryItem } from "./types";

type Listing = { items: HistoryItem[]; total: number; facets: HistoryFacets };
type Preset = "1h" | "8h" | "24h" | "7d" | "14d" | "30d" | "custom";
type Unit = "ms" | "s" | "min";

const PAGE_SIZE = 100;
const PRESETS: { value: Exclude<Preset, "custom">; label: string; ms: number }[] = [
  { value: "1h", label: "Last hour", ms: 3_600_000 },
  { value: "8h", label: "Last 8 hours", ms: 8 * 3_600_000 },
  { value: "24h", label: "Last 24 hours", ms: 86_400_000 },
  { value: "7d", label: "Last 7 days", ms: 7 * 86_400_000 },
  { value: "14d", label: "Last 14 days", ms: 14 * 86_400_000 },
  { value: "30d", label: "Last 30 days", ms: 30 * 86_400_000 },
];
const REFRESH_EVERY = [{ label: "1 minute", min: 1 }, { label: "5 minutes", min: 5 }, { label: "10 minutes", min: 10 }, { label: "30 minutes", min: 30 }, { label: "1 hour", min: 60 }, { label: "2 hours", min: 120 }];
const UNIT_MS: Record<Unit, number> = { ms: 1, s: 1000, min: 60_000 };
const STATUSES = [{ value: "FINISHED", label: "Finished" }, { value: "FAILED", label: "Failed" }, { value: "CANCELED", label: "Canceled" }];
const OPTIONAL_COLUMNS = [
  { key: "started", label: "Started at" }, { key: "ended", label: "Ended at" }, { key: "duration", label: "Duration" },
  { key: "rows", label: "Rows returned" }, { key: "source", label: "Source" }, { key: "type", label: "Statement type" },
  { key: "compute", label: "Compute" }, { key: "user", label: "User" },
];
const DEFAULT_COLUMNS = ["started", "duration", "source", "user"];

const dateText = (iso: string) => new Date(iso).toLocaleString("en-US", { year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false });
const hint = (ms: number, now: number) => {
  const d = new Date(now - ms);
  return ms >= 86_400_000 ? d.toLocaleDateString("en-US", { month: "short", day: "numeric" }) : d.toLocaleTimeString("en-US", { hour: "2-digit", minute: "2-digit", hour12: false });
};
const statementType = (s: string) => /^[A-Za-z]+/.exec(s.trimStart())?.[0].toUpperCase() ?? "-";
const toLocalInput = (d: Date) => new Date(d.getTime() - d.getTimezoneOffset() * 60_000).toISOString().slice(0, 16);

/** Bar whose length follows the duration on a log scale, so a 20 ms and a 20 s statement both read at a glance. */
function DurationBar({ ms, failed }: { ms: number; failed: boolean }) {
  const width = Math.round(Math.min(44, Math.max(8, 6 + 9 * Math.log10(Math.max(ms, 100) / 100))));
  return <span aria-hidden className={cx("inline-block h-1.5 shrink-0 rounded-full", failed ? "bg-[var(--err)]" : "bg-[image:var(--grad-primary)]")} style={{ width }} />;
}

function DurationFilter({ onApply, active }: { onApply: (ms: number | null) => void; active: boolean }) {
  const [open, setOpen] = useState(false);
  const [value, setValue] = useState("");
  const [unit, setUnit] = useState<Unit>("ms");
  const anchor = useRef<HTMLButtonElement>(null);
  const apply = () => {
    const n = Number(value);
    onApply(value.trim() === "" || !Number.isFinite(n) ? null : Math.round(Math.max(0, n) * UNIT_MS[unit]));
    setOpen(false);
  };
  return (
    <>
      <button ref={anchor} type="button" aria-expanded={open} onClick={() => setOpen(!open)} className={filterTrigger(open, active)}>
        Duration{active && `: > ${value} ${unit}`}<ChevronDown size={16} className="text-[var(--muted)]" />
      </button>
      <Popover anchorRef={anchor} open={open} onClose={() => setOpen(false)} style={{ width: 260 }} className="p-4">
        <div className="mb-2 font-semibold">Duration greater than</div>
        <div className="flex gap-2">
          <Input type="number" min={0} value={value} onChange={(e) => setValue(e.target.value)} placeholder="Duration" aria-label="Minimum duration" autoFocus
            onKeyDown={(e) => { if (e.key === "Enter") apply(); }} wrapperClassName="w-[104px]" />
          <Select<Unit> value={unit} onChange={setUnit} aria-label="Unit" className="!min-w-0 flex-1" options={[{ value: "ms", label: "ms" }, { value: "s", label: "s" }, { value: "min", label: "min" }]} />
        </div>
        <div className="mt-4 flex justify-end gap-2">
          {active && <Button onClick={() => { setValue(""); onApply(null); setOpen(false); }}>Clear</Button>}
          <Button variant="primary" onClick={apply}>Apply</Button>
        </div>
      </Popover>
    </>
  );
}

function SourceFilter({ sources, value, onChange }: { sources: string[]; value: string[]; onChange: (v: string[]) => void }) {
  const [open, setOpen] = useState(false);
  const [q, setQ] = useState("");
  const shown = sources.filter((s) => s.toLowerCase().includes(q.trim().toLowerCase()));
  const close = () => { setOpen(false); setQ(""); };
  return (
    <>
      <button type="button" onClick={() => setOpen(true)} className={filterTrigger(false, value.length > 0)}>
        {value.length ? `Source: ${value.length === 1 ? value[0] : `${value.length} selected`}` : "Source"}<ChevronDown size={16} className="text-[var(--muted)]" />
      </button>
      {open && (
        <Dialog title="Select a source" description="Where the statement was run from." width={560} onClose={close}
          footer={<><Button onClick={() => onChange([])} disabled={value.length === 0}>Clear</Button><Button variant="primary" onClick={close}>Done</Button></>}>
          <SearchInput value={q} onValueChange={setQ} placeholder="Search" aria-label="Search sources" wrapperClassName="w-full" autoFocus />
          <div className="mb-1 mt-4 text-[12px] font-semibold uppercase tracking-wide text-[var(--muted)]">Sources ({shown.length})</div>
          {shown.length === 0 && <div className="py-2 text-[var(--muted)]">No sources recorded yet.</div>}
          {shown.map((s) => (
            <label key={s} className="flex min-h-8 cursor-pointer items-center gap-2 rounded-md px-1 hover:bg-[var(--hover)]">
              <input type="checkbox" checked={value.includes(s)} onChange={() => onChange(value.includes(s) ? value.filter((x) => x !== s) : [...value, s])} className={CHECK} />
              <span className="min-w-0 truncate">{s}</span>
            </label>
          ))}
        </Dialog>
      )}
    </>
  );
}

export default function HistoryPage() {
  const { status } = useAuth();
  const me = status.user?.username;
  const [users, setUsers] = useState<string[]>([]);
  const [preset, setPreset] = useState<Preset>("7d");
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const [engines, setEngines] = useState<string[]>([]);
  const [minMs, setMinMs] = useState<number | null>(null);
  const [statuses, setStatuses] = useState<string[]>([]);
  const [types, setTypes] = useState<string[]>([]);
  const [sources, setSources] = useState<string[]>([]);
  const [statementId, setStatementId] = useState("");
  const [usesAi, setUsesAi] = useState(false);
  const [page, setPage] = useState(0);
  const [reload, setReload] = useState(0);
  const [now, setNow] = useState(() => Date.now());
  const [autoMin, setAutoMin] = useState<number | null>(null);
  const [data, setData] = useState<Listing | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [openId, setOpenId] = useState<string | null>(null);
  const [expanded, setExpanded] = useState<string | null>(null);
  const [columns, setColumns] = usePersisted<string[]>("ls-history-columns", DEFAULT_COLUMNS);
  const [stable, setStable] = useState<Listing["facets"] | null>(null);

  useEffect(() => {
    let cancelled = false;
    const sp = new URLSearchParams({ limit: String(PAGE_SIZE), offset: String(page * PAGE_SIZE) });
    if (preset === "custom") {
      if (from) sp.set("since", new Date(from).toISOString());
      if (to) sp.set("until", new Date(to).toISOString());
    } else {
      sp.set("since", new Date(Date.now() - PRESETS.find((p) => p.value === preset)!.ms).toISOString());
    }
    if (minMs !== null) sp.set("min_duration_ms", String(minMs));
    for (const [param, vals] of [["user", users], ["engine", engines], ["status", statuses], ["statement_type", types], ["source", sources]] as const) vals.forEach((v) => sp.append(param, v));
    if (statementId.trim()) sp.set("statement_id", statementId.trim());
    if (usesAi) sp.set("uses_ai", "true");
    const timer = setTimeout(() => {
      api<Listing>(`/api/history?${sp}`)
        .then((r) => { if (!cancelled) { setData(r); setStable((s) => s ?? r.facets); setError(null); } })
        .catch((e: Error) => { if (!cancelled) setError(e.message); });
    }, 150);
    return () => { cancelled = true; clearTimeout(timer); };
  }, [users, preset, from, to, engines, minMs, statuses, types, sources, statementId, usesAi, page, reload]);

  useEffect(() => {
    if (autoMin === null) return;
    const t = setInterval(() => { setNow(Date.now()); setReload((n) => n + 1); }, autoMin * 60_000);
    return () => clearInterval(t);
  }, [autoMin]);

  const facets = data?.facets ?? stable;
  const opened = data?.items.find((h) => h.id === openId) ?? null;
  const rangeLabel = preset === "custom" ? "Custom range" : PRESETS.find((p) => p.value === preset)!.label;
  const filtered = users.length + engines.length + statuses.length + types.length + sources.length > 0 || minMs !== null || statementId.trim() !== "" || usesAi;
  const pages = data ? Math.max(1, Math.ceil(data.total / PAGE_SIZE)) : 1;
  const set = <T,>(fn: (v: T) => void) => (v: T) => { fn(v); setPage(0); };
  const refreshNow = () => { setNow(Date.now()); setReload((n) => n + 1); };
  const clearFilters = () => { setUsers([]); setEngines([]); setStatuses([]); setTypes([]); setSources([]); setMinMs(null); setStatementId(""); setUsesAi(false); setPage(0); };

  const presetItems: MenuEntry[] = [
    ...PRESETS.map((p): MenuEntry => ({
      label: <span>{p.label} <span className="ml-1 text-[12px] text-[var(--muted)]">from {hint(p.ms, now)}</span></span>,
      trailing: preset === p.value ? <Check size={14} className="text-[var(--accent-text)]" /> : undefined,
      onSelect: () => { setPreset(p.value); setPage(0); },
    })),
    { type: "separator" },
    { label: "Custom date range", icon: <CalendarClock />, trailing: preset === "custom" ? <Check size={14} className="text-[var(--accent-text)]" /> : undefined,
      onSelect: () => { setFrom(toLocalInput(new Date(now - 86_400_000))); setTo(toLocalInput(new Date(now))); setPreset("custom"); setPage(0); } },
  ];
  const refreshItems: MenuEntry[] = [
    ...(autoMin !== null ? [{ label: "Turn off auto refresh", onSelect: () => setAutoMin(null) } as MenuEntry, { type: "separator" } as MenuEntry] : []),
    { type: "label", label: "Refresh every" },
    ...REFRESH_EVERY.map((r): MenuEntry => ({ label: r.label, icon: autoMin === r.min ? <Check /> : <span className="size-4" />, onSelect: () => setAutoMin(r.min) })),
  ];

  const shown = OPTIONAL_COLUMNS.filter((c) => columns.includes(c.key));
  const cols: Column<HistoryItem>[] = [
    {
      key: "status", header: "Status", width: "100px",
      cell: (h) => (h.status === "FAILED" ? <Badge tone="err" dot>Failed</Badge> : h.status === "CANCELED" ? <Badge tone="warn" dot>Canceled</Badge> : <Badge tone="ok" dot>Finished</Badge>),
    },
    {
      key: "query", header: "Query",
      cell: (h) => {
        const open = expanded === h.id;
        return (
          <span className="flex min-w-0 items-start gap-1">
            <IconButton label={open ? "Collapse query text" : "Expand query text"} icon={open ? <ChevronDown /> : <ChevronRight />} size="sm" tooltip={false} disabled={h.statement === null}
              onClick={(e) => { e.stopPropagation(); setExpanded(open ? null : h.id); }} />
            <span className={cx("mono min-w-0 flex-1 pt-px text-[12px] leading-5 text-[var(--accent-text)]", open ? "whitespace-pre-wrap [overflow-wrap:anywhere]" : "truncate")} title={open || h.statement === null ? undefined : h.statement}>
              {h.statement === null ? <EncryptedLabel label="Encrypted statement" /> : open ? h.statement : h.statement.replace(/\s+/g, " ")}
            </span>
          </span>
        );
      },
    },
    ...shown.map((c): Column<HistoryItem> => {
      const base = { key: c.key, header: c.label };
      switch (c.key) {
        case "started": return { ...base, width: "160px", cell: (h) => <span className="text-[var(--muted)]">{dateText(h.started_at)}</span> };
        case "ended": return { ...base, width: "160px", cell: (h) => <span className="text-[var(--muted)]">{dateText(new Date(new Date(h.started_at).getTime() + h.duration_ms).toISOString())}</span> };
        case "duration": return { ...base, width: "116px", cell: (h) => <span className="flex items-center gap-2"><DurationBar ms={h.duration_ms} failed={h.status !== "FINISHED"} /><span className="tabular-nums">{formatDuration(h.duration_ms)}</span></span> };
        case "rows": return { ...base, width: "100px", align: "right", cell: (h) => (h.status !== "FINISHED" ? <span className="text-[var(--faint)]">-</span> : h.row_count.toLocaleString()) };
        case "source": return { ...base, width: "112px", cell: (h) => <span title={h.source}>{h.source}</span> };
        case "type": return { ...base, width: "110px", cell: (h) => (h.statement === null ? <span className="text-[var(--faint)]">-</span> : <Badge>{statementType(h.statement)}</Badge>) };
        case "compute": return { ...base, width: "104px", cell: (h) => <span>{h.engine}</span> };
        default: return { ...base, width: "176px", cell: (h) => <OwnerCell owner={h.user} /> };
      }
    }),
    {
      key: "columns", width: "40px", align: "right",
      header: <ColumnMenu columns={OPTIONAL_COLUMNS} visible={columns} onChange={setColumns} />,
      cell: () => null,
    },
  ];

  const empty = error ? null : (
    filtered || preset !== "7d"
      ? <EmptyState art="search" title="No queries match these filters" description="Adjust the time range or clear the filters to see more statements." action={filtered ? <Button onClick={clearFilters}>Clear filters</Button> : undefined} />
      : <EmptyState art="data" title="No queries in the last 7 days" description="Statements run from the SQL editor, alerts, Vyx and other tools appear here once they finish." action={<Button variant="primary" href="/sql?new=1">Open SQL editor</Button>} />
  );

  return (
    <Page>
      <PageHeader icon={<HistoryIcon />} iconHue="blue" title="Query history" description="Every statement run from the SQL editor, alerts, Vyx and other tools."
        actions={(
          <>
            <FeedbackLink area="Query history" />
            <div className="flex items-center">
              <Button icon={<RefreshCw />} onClick={refreshNow} className="rounded-r-none border-r-0" aria-label="Refresh">Refresh{autoMin !== null && <span className="text-[var(--muted)]">{` (every ${autoMin} min)`}</span>}</Button>
              <Menu align="end" items={refreshItems} trigger={<Button aria-label="Refresh interval" className="w-8 rounded-l-none px-0!" iconRight={<ChevronDown />} />} />
            </div>
          </>
        )} />

      <div className="mb-3 flex flex-wrap items-center gap-2">
        {facets && <MultiSelect label="User" options={facets.users.map((u) => ({ value: u, label: u === me ? `Me (${u})` : u, text: u, icon: <User /> }))} value={users} onChange={set(setUsers)} menuWidth={240} />}
        {preset === "custom" ? (
          <div className="inline-flex items-center gap-2">
            <Input type="datetime-local" value={from} onChange={(e) => { setFrom(e.target.value); setPage(0); }} aria-label="Start" />
            <span className="text-[var(--muted)]">to</span>
            <Input type="datetime-local" value={to} onChange={(e) => { setTo(e.target.value); setPage(0); }} aria-label="End" />
            <Menu items={presetItems} trigger={<IconButton label="Choose a preset range" icon={<CalendarClock />} />} />
          </div>
        ) : (
          <Menu items={presetItems} trigger={<button type="button" aria-label="Time range" className={filterTrigger(false, false)}><CalendarClock size={16} className="text-[var(--muted)]" />{rangeLabel}<ChevronDown size={16} className="text-[var(--muted)]" /></button>} />
        )}
        {facets && <MultiSelect label="Compute" options={facets.engines.map((e) => ({ value: e, label: e }))} value={engines} onChange={set(setEngines)} menuWidth={260} />}
        <DurationFilter active={minMs !== null} onApply={set(setMinMs)} />
        <MultiSelect label="Status" searchable={false} options={STATUSES} value={statuses} onChange={set(setStatuses)} menuWidth={180} />
        {facets && <MultiSelect label="Statement" options={facets.statement_types.map((t) => ({ value: t, label: t }))} value={types} onChange={set(setTypes)} menuWidth={220} />}
        {facets && <SourceFilter sources={facets.sources} value={sources} onChange={set(setSources)} />}
        <button type="button" aria-pressed={usesAi} onClick={() => { setUsesAi(!usesAi); setPage(0); }} title="Only statements that called a Document Intelligence function" className={filterTrigger(false, usesAi)}>
          <Sparkles size={16} className="text-[var(--muted)]" />Uses AI
        </button>
        <SearchInput value={statementId} onValueChange={(v) => { setStatementId(v); setPage(0); }} placeholder="Statement ID" aria-label="Statement ID" wrapperClassName="w-[200px]" />
        {filtered && <Button variant="ghost" onClick={clearFilters}>Clear filters</Button>}
        {data && <span className="ml-auto text-[var(--muted)]">{data.total.toLocaleString()} {data.total === 1 ? "query" : "queries"}</span>}
      </div>

      {error && <LoadError message={error} onRetry={() => { setError(null); refreshNow(); }} />}

      {data?.items.some((h) => h.content_locked) && <LockedContent className="mb-3" />}
      <TableMinWidth columns={cols} min={220}>
        <Table columns={cols} rows={data?.items ?? []} rowKey={(h) => h.id} loading={!data && !error} empty={empty} selectedKey={openId} onRowClick={(h) => setOpenId(h.id)} />
      </TableMinWidth>

      {data && data.total > PAGE_SIZE && (
        <div className="mt-4 flex items-center justify-end gap-3 text-[var(--muted)]">
          <span>Page {page + 1} of {pages}</span>
          <Button onClick={() => setPage(page - 1)} disabled={page === 0}>Previous</Button>
          <Button onClick={() => setPage(page + 1)} disabled={page + 1 >= pages}>Next</Button>
        </div>
      )}
      {opened && <StatementPanel item={opened} onClose={() => setOpenId(null)} />}
    </Page>
  );
}
