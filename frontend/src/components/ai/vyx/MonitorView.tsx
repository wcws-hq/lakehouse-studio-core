// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { useMemo, useRef, useState, type ReactNode } from "react";
import { CalendarDays, ChevronDown, Lock, MessageSquare, ThumbsDown, ThumbsUp, Users } from "lucide-react";
import { api } from "@/app/lib";
import LockedContent from "@/components/ai-governance/LockedContent";
import { Badge, Button, Chip, EmptyState, IconTile, Input, Menu, Popover, toast, cx, type Column, Table, type Hue, type SortState } from "@/components/shell";
import { Check, ErrorBanner, useFetch } from "@/components/admin/ui";
import { canEditSpace } from "./spaceApi";
import type { VyxSpace, MonitorCounts, MonitorRow, Monitoring } from "./types";
import { fmtDateTime } from "./SpaceDetailsPanel";

const iso = (d: Date) => d.toISOString().slice(0, 10);
const daysAgo = (n: number) => iso(new Date(Date.now() - n * 86_400_000));
const PRESETS = [{ label: "Last 7 days", days: 6 }, { label: "Last 30 days", days: 29 }, { label: "Last 90 days", days: 89 }];

function FilterMenu({ label, options, value, onChange }: { label: string; options: { value: string; label: string }[]; value: string[]; onChange: (v: string[]) => void }) {
  const [open, setOpen] = useState(false);
  const anchor = useRef<HTMLSpanElement>(null);
  return (
    <>
      <span ref={anchor} className="inline-flex">
        <Chip selected={value.length > 0} onClick={() => setOpen((o) => !o)}>
          {label}{value.length > 0 && <span className="rounded-full bg-[var(--accent-bg)] px-1.5 text-[11px] leading-4 text-[var(--accent-text)] tnum">{value.length}</span>}<ChevronDown className="text-[var(--muted)]" />
        </Chip>
      </span>
      <Popover anchorRef={anchor} open={open} onClose={() => setOpen(false)} className="min-w-[200px] p-2">
        {options.length === 0 && <div className="px-2 py-1.5 text-[var(--muted)]">No values yet</div>}
        <div className="space-y-1">
          {options.map((o) => (
            <div key={o.value} className="rounded-md px-2 py-1 hover:bg-[var(--hover)]">
              <Check checked={value.includes(o.value)} onChange={(v) => onChange(v ? [...value, o.value] : value.filter((x) => x !== o.value))}>{o.label}</Check>
            </div>
          ))}
        </div>
      </Popover>
    </>
  );
}

function Stat({ label, now, before, icon, hue }: { label: string; now: number; before: number; icon: ReactNode; hue: Hue }) {
  const diff = now - before;
  return (
    <div className="rounded-xl border border-[var(--line)] bg-[var(--surface-1)] p-4 shadow-[var(--shadow-card)]">
      <div className="flex items-center gap-2.5 text-[var(--muted)]"><IconTile icon={icon} hue={hue} size="md" />{label}</div>
      <div className="mt-3 text-[28px] font-semibold leading-9 tracking-[-0.02em] tnum">{now.toLocaleString()}</div>
      <div className="mt-1.5">
        <Badge tone={diff === 0 ? "neutral" : diff > 0 ? "ok" : "err"}>{diff === 0 ? "No change" : `${diff > 0 ? "+" : "-"}${Math.abs(diff).toLocaleString()} vs previous period`}</Badge>
      </div>
    </div>
  );
}

export default function MonitorView({ space }: { space: VyxSpace }) {
  const [start, setStart] = useState(daysAgo(29));
  const [end, setEnd] = useState(daysAgo(0));
  const [type, setType] = useState<string[]>([]);
  const [rating, setRating] = useState<string[]>([]);
  const [request, setRequest] = useState<string[]>([]);
  const [users, setUsers] = useState<string[]>([]);
  const [status, setStatus] = useState<string[]>([]);
  const [newestFirst, setNewestFirst] = useState(true);
  const valid = start <= end && (Date.parse(end) - Date.parse(start)) / 86_400_000 < 400;
  const { data, error: loadError, reload } = useFetch<Monitoring>(valid ? `/api/vyx/spaces/${space.id}/monitoring?start=${start}&end=${end}` : null);
  const editable = canEditSpace(space);

  const rows = useMemo(() => {
    const list = (data?.items ?? []).filter((r) => (!type.length || type.includes(r.type)) && (!rating.length || (r.rating && rating.includes(r.rating)))
      && (!request.length || (r.review && request.includes(r.review))) && (!users.length || users.includes(r.user)) && (!status.length || status.includes(r.status)));
    return newestFirst ? list : [...list].reverse();
  }, [data, type, rating, request, users, status, newestFirst]);

  const preset = PRESETS.find((p) => start === daysAgo(p.days) && end === daysAgo(0));
  const zero: MonitorCounts = { total: 0, users: 0, up: 0, down: 0 };
  const s = data?.summary ?? zero;
  const p = data?.previous ?? zero;
  const sort: SortState = { key: "created", dir: newestFirst ? "desc" : "asc" };

  async function markReviewed(r: MonitorRow) {
    if (!r.id) return;
    try { await api(`/api/vyx/messages/${r.id}/review`, { method: "POST", body: JSON.stringify({ state: "reviewed" }) }); toast.success("Marked as reviewed"); reload(); } catch (e) { toast.error(e); }
  }

  if (!editable) return <EmptyState art="chart" title="Monitoring needs edit access" description="You need edit access to this space to see its monitoring." />;

  const columns: Column<MonitorRow>[] = [
    { key: "question", header: "Question", width: "24%", cell: (r) => r.content_locked
      ? <Link href={`/vyx/${space.id}?c=${r.conversation_id}`} className="inline-flex max-w-full items-center gap-1 text-[var(--muted)] hover:underline"><Lock size={12} aria-hidden className="shrink-0" /><span className="truncate">Encrypted question</span></Link>
      : <Link href={`/vyx/${space.id}?c=${r.conversation_id}`} className="block truncate hover:text-[var(--accent-text)] hover:underline" title={r.question}>{r.question}</Link> },
    { key: "type", header: "Type", width: "120px", cell: (r) => <Badge tone={r.type === "benchmark" ? "violet" : "neutral"} className="capitalize">{r.type}</Badge> },
    { key: "rating", header: "Rating", width: "80px", cell: (r) => r.rating === "positive" ? <ThumbsUp size={16} className="text-[var(--ok)]" aria-label="Positive" /> : r.rating === "negative" ? <ThumbsDown size={16} className="text-[var(--err)]" aria-label="Negative" /> : <span className="text-[var(--faint)]">-</span> },
    {
      key: "request", header: "Request", width: "210px",
      cell: (r) => r.review === "requested"
        ? <span className="flex items-center gap-1"><Badge tone="warn">Requested</Badge><Button size="sm" variant="link" onClick={() => { void markReviewed(r); }}>Mark reviewed</Button></span>
        : r.review === "reviewed" ? <Badge tone="ok">Reviewed</Badge> : <span className="text-[var(--faint)]">-</span>,
    },
    { key: "comment", header: "Comment", cell: (r) => <span className="block truncate text-[var(--muted)]" title={r.comment ?? ""}>{r.content_locked ? "Encrypted" : r.comment || "-"}</span> },
    { key: "user", header: "User", width: "150px", cell: (r) => <span className="block truncate" title={r.user}>{r.user || "-"}</span> },
    { key: "created", header: "Created", width: "170px", sortable: true, cell: (r) => <span className="text-[var(--muted)]" title={r.created_at}>{fmtDateTime(r.created_at)}</span> },
    { key: "updated", header: "Last updated", width: "170px", cell: (r) => <span className="text-[var(--muted)]">{fmtDateTime(r.updated_at)}</span> },
  ];

  return (
    <div className="h-full overflow-auto pb-2">
      <section aria-label="Activity digest">
        <div className="flex flex-wrap items-center gap-3">
          <h2 className="text-[16px] font-semibold">Activity digest</h2>
          <div className="ml-auto flex flex-wrap items-center gap-2">
            <Menu trigger={<Button icon={<CalendarDays />} iconRight={<ChevronDown />}>{preset?.label ?? `${start} to ${end}`}</Button>}
              items={PRESETS.map((x) => ({ label: x.label, onSelect: () => { setStart(daysAgo(x.days)); setEnd(daysAgo(0)); } }))} />
            <Input type="date" aria-label="Start date" value={start} max={end} onChange={(e) => e.target.value && setStart(e.target.value)} wrapperClassName="w-[150px]" />
            <span className="text-[var(--muted)]">to</span>
            <Input type="date" aria-label="End date" value={end} min={start} max={daysAgo(0)} onChange={(e) => e.target.value && setEnd(e.target.value)} wrapperClassName="w-[150px]" />
          </div>
        </div>
        <div className="mt-3 grid grid-cols-2 gap-3 xl:grid-cols-4">
          <Stat label="Total questions" now={s.total} before={p.total} icon={<MessageSquare />} hue="blue" />
          <Stat label="Unique users" now={s.users} before={p.users} icon={<Users />} hue="cyan" />
          <Stat label="Thumbs up" now={s.up} before={p.up} icon={<ThumbsUp />} hue="emerald" />
          <Stat label="Thumbs down" now={s.down} before={p.down} icon={<ThumbsDown />} hue="rose" />
        </div>
      </section>

      <p className="mb-3 mt-6 text-[var(--muted)]">History of the activities within your space. Understand the errors, feedback, and results the space is returning.</p>
      {loadError && <ErrorBanner>{loadError}</ErrorBanner>}
      {!valid && <ErrorBanner>{start > end ? "The start date is after the end date." : "Pick a range of at most 400 days."}</ErrorBanner>}
      {data?.truncated && <p className="mb-3 text-[var(--muted)]">Showing the newest 1,000 questions of this range. The totals above count all of them. Narrow the dates to see older ones.</p>}

      {rows.some((r) => r.content_locked) && <LockedContent className="mb-3" />}
      <div className="mb-3 flex flex-wrap items-center gap-2">
        <FilterMenu label="Conversation type" value={type} onChange={setType} options={[{ value: "normal", label: "Normal" }, { value: "benchmark", label: "Benchmark" }]} />
        <FilterMenu label="Rating" value={rating} onChange={setRating} options={[{ value: "positive", label: "Positive" }, { value: "negative", label: "Negative" }]} />
        <FilterMenu label="Request" value={request} onChange={setRequest} options={[{ value: "requested", label: "Requested" }, { value: "reviewed", label: "Reviewed" }]} />
        <FilterMenu label="User" value={users} onChange={setUsers} options={(data?.users ?? []).map((u) => ({ value: u, label: u }))} />
        <FilterMenu label="Status" value={status} onChange={setStatus} options={[{ value: "pending", label: "Pending" }, { value: "failed", label: "Failed" }, { value: "completed", label: "Completed" }]} />
        <span className={cx("ml-auto text-[12px] text-[var(--muted)] tnum", !data && "invisible")}>{rows.length.toLocaleString()} question{rows.length === 1 ? "" : "s"}</span>
      </div>

      {(rows.length > 0 || (!data && !loadError && valid)) && (
        <Table columns={columns} rows={rows} rowKey={(r) => `${r.conversation_id}-${r.id ?? r.created_at}`} sort={sort} onSort={() => setNewestFirst((v) => !v)} loading={!data && !loadError && valid} />
      )}
      {data && rows.length === 0 && (
        <EmptyState art={data.items.length === 0 ? "chart" : "search"} title={data.items.length === 0 ? "No questions in this range" : "No questions match these filters"}
          description={data.items.length === 0 ? "Questions asked in this space show up here with their ratings and review requests." : "Clear a filter or widen the dates."} />
      )}
    </div>
  );
}
