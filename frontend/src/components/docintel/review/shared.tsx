// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useMemo, useState } from "react";
import { PersonSelect } from "@/components/directory/PersonSelect";
import { useDirectoryNames } from "@/components/directory/directory";
import { Chip, Select, Tooltip, cx, type SelectOption } from "@/components/shell";
import { useFetch } from "../api";
import type { Priority, QueueRecord, ReviewItem, ReviewStatus } from "../types";

// ---------------------------------------------------------------- status groups

/** Statuses of an item somebody still has to look at. */
const ACTIVE_STATUSES: ReviewStatus[] = ["open", "in_review", "escalated"];
/** Statuses of an item a person already decided. */
export const RESOLVED_STATUSES: ReviewStatus[] = ["accepted", "corrected", "rejected", "closed"];
export const isActive = (s: string): boolean => (ACTIVE_STATUSES as string[]).includes(s);

export const PRIORITIES: Priority[] = ["low", "normal", "high", "urgent"];
export const PRIORITY_OPTIONS: SelectOption<Priority>[] = [
  { value: "low", label: "Low" }, { value: "normal", label: "Normal" }, { value: "high", label: "High" }, { value: "urgent", label: "Urgent" },
];

/** Name of the document of an item; the id while the API did not send the file name. */
export function itemTitle(it: ReviewItem): string {
  return it.document_name || it.document_id || it.id;
}

// ---------------------------------------------------------------- time

/** Re-renders every `ms` so countdowns stay true while a screen is open. */
export function useNow(ms = 30_000): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const id = setInterval(() => setNow(Date.now()), ms);
    return () => clearInterval(id);
  }, [ms]);
  return now;
}

/** "3h 12m", "2d 4h", "45m", "<1m". */
function spanText(ms: number): string {
  const m = Math.floor(Math.abs(ms) / 60_000);
  if (m < 1) return "<1m";
  if (m < 60) return `${m}m`;
  const h = Math.floor(m / 60);
  if (h < 24) return `${h}h ${m % 60}m`;
  return `${Math.floor(h / 24)}d ${h % 24}h`;
}

export type Sla = { label: string; tone: "ok" | "warn" | "err" | "neutral"; overdue: boolean };

/** The SLA clock of an item: how long until it is due, or how long it is overdue. Resolved items have none. */
function slaState(it: Pick<ReviewItem, "due_at" | "status">, now: number): Sla | null {
  if (!it.due_at || !isActive(it.status)) return null;
  const due = Date.parse(it.due_at);
  if (Number.isNaN(due)) return null;
  const left = due - now;
  if (left < 0) return { label: `Overdue by ${spanText(left)}`, tone: "err", overdue: true };
  return { label: `Due in ${spanText(left)}`, tone: left < 3_600_000 ? "warn" : "neutral", overdue: false };
}

const SLA_TONE = { ok: "text-[var(--ok)]", warn: "text-[var(--warn)]", err: "text-[var(--err)]", neutral: "text-[var(--muted)]" } as const;

/** A short due or overdue label colored by urgency. */
export function SlaChip({ item, now, className }: { item: Pick<ReviewItem, "due_at" | "status">; now: number; className?: string }) {
  const s = slaState(item, now);
  if (!s) return <span className="text-[var(--faint)]">-</span>;
  return <span className={cx("whitespace-nowrap text-[12px] tabular-nums", SLA_TONE[s.tone], s.overdue && "font-medium", className)}>{s.label}</span>;
}

// ---------------------------------------------------------------- people

/** `name(username)` gives the display name of a username (looked up in batches through the people picker API), and "Unassigned" for nobody. */
export function useUsers(): { name: (username: string | null | undefined) => string } {
  const nameOf = useDirectoryNames();
  return useMemo(() => ({ name: (u: string | null | undefined) => (u ? nameOf(u) : "Unassigned") }), [nameOf]);
}

const HUES = ["", "-2", "-3", "-4", "-5", "-6"] as const;

function hueOf(s: string): string {
  let h = 0;
  for (let i = 0; i < s.length; i++) h = (h * 31 + s.charCodeAt(i)) >>> 0;
  return HUES[h % HUES.length];
}

export function initials(label: string): string {
  const parts = label.trim().split(/[\s._@-]+/).filter(Boolean);
  if (parts.length === 0) return "?";
  return ((parts[0][0] ?? "") + (parts.length > 1 ? parts[parts.length - 1][0] ?? "" : "")).toUpperCase();
}

/** Round initials of a person on a tint picked from the username. */
export function Avatar({ username, name, size = 24, className }: { username: string; name?: string; size?: number; className?: string }) {
  const hue = hueOf(username);
  const shown = name ?? username;
  return (
    <Tooltip label={shown}>
      <span role="img" aria-label={shown} className={cx("inline-flex shrink-0 items-center justify-center rounded-full font-semibold", className)}
        style={{ width: size, height: size, fontSize: Math.max(9, Math.round(size * 0.4)), background: `var(--accent${hue}-bg)`, color: `var(--accent${hue === "" ? "-text" : hue})`, boxShadow: `inset 0 0 0 1px var(--accent${hue}-line)` }}>
        {initials(shown)}
      </span>
    </Tooltip>
  );
}

/** Overlapping avatars of a list of usernames, with a +N counter beyond `max`. */
export function AvatarStack({ users, name, max = 4, size = 24 }: { users: string[]; name: (u: string) => string; max?: number; size?: number }) {
  if (users.length === 0) return <span className="text-[12px] text-[var(--faint)]">Unassigned</span>;
  const shown = users.slice(0, max);
  return (
    <span className="inline-flex items-center" role="group" aria-label={`Assignees: ${users.map(name).join(", ")}`}>
      {shown.map((u, i) => <Avatar key={u} username={u} name={name(u)} size={size} className={cx("ring-2 ring-[var(--surface-1)]", i > 0 && "-ml-1.5")} />)}
      {users.length > max && <span className="ml-1.5 text-[12px] text-[var(--muted)]">+{users.length - max}</span>}
    </span>
  );
}

/** Avatar and display name of the assignee of an item. */
export function Assignee({ username, name }: { username: string | null; name: (u: string | null) => string }) {
  if (!username) return <span className="text-[var(--faint)]">Unassigned</span>;
  return <span className="inline-flex min-w-0 items-center gap-1.5"><Avatar username={username} name={name(username)} size={20} /><span className="truncate">{name(username)}</span></span>;
}

// ---------------------------------------------------------------- queues

/** The queues of a project (cards, filters, escalation targets). */
export function useQueues(projectId: string) {
  const res = useFetch<{ items: QueueRecord[] }>(`/api/docintel/queues?project_id=${encodeURIComponent(projectId)}`);
  const queues = res.data?.items ?? null;
  const nameOf = useMemo(() => {
    const m = new Map((queues ?? []).map((q) => [q.id, q.name]));
    return (id: string | null | undefined) => (id ? m.get(id) ?? id : "-");
  }, [queues]);
  return { queues, nameOf, error: res.error, reload: res.reload };
}

// ---------------------------------------------------------------- filters

export type ItemFilters = { status: string; priority: string; assignee: string; queue: string; mine: boolean; overdue: boolean };
export const NO_FILTERS: ItemFilters = { status: "", priority: "", assignee: "", queue: "", mine: false, overdue: false };
export const filtersActive = (f: ItemFilters): boolean => JSON.stringify(f) !== JSON.stringify(NO_FILTERS);

/** Query parameters of GET /review/items for a set of filters. The status `active` means every item still to review. */
export function filterParams(f: ItemFilters): Record<string, string | boolean | undefined> {
  return {
    status: f.status && f.status !== "active" ? f.status : undefined, open_only: f.status === "active" ? true : undefined,
    priority: f.priority || undefined, assignee: f.assignee || undefined, queue_id: f.queue || undefined, mine: f.mine || undefined, overdue: f.overdue || undefined,
  };
}

const STATUS_OPTIONS: SelectOption[] = [
  { value: "", label: "Any status" }, { value: "active", label: "Still to review" }, { value: "open", label: "Open" }, { value: "in_review", label: "In review" },
  { value: "escalated", label: "Escalated" }, { value: "accepted", label: "Accepted" }, { value: "corrected", label: "Corrected" }, { value: "rejected", label: "Rejected" },
];

/** Filter row shared by the all-items list and the queue list. `queues` adds the queue filter (cross-queue list). */
export function ItemFiltersBar({ value, onChange, queues, hideStatus }: {
  value: ItemFilters; onChange: (f: ItemFilters) => void; queues?: QueueRecord[]; hideStatus?: boolean;
}) {
  const set = (patch: Partial<ItemFilters>) => onChange({ ...value, ...patch });
  return (
    <div className="flex flex-wrap items-center gap-2" role="group" aria-label="Filter review items">
      {!hideStatus && <Select value={value.status} onChange={(status) => set({ status })} options={STATUS_OPTIONS} aria-label="Status" className="w-[150px]" />}
      {queues && <Select value={value.queue} onChange={(queue) => set({ queue })} aria-label="Queue" className="w-[170px]"
        options={[{ value: "", label: "All queues" }, ...queues.map((q) => ({ value: q.id, label: q.name }))]} />}
      <Select value={value.priority} onChange={(priority) => set({ priority })} aria-label="Priority" className="w-[140px]"
        options={[{ value: "", label: "Any priority" }, ...PRIORITY_OPTIONS]} />
      <PersonSelect value={value.assignee} onChange={(assignee) => set({ assignee, mine: false })} label="Assignee" emptyLabel="Anyone" className="w-[200px]" />
      <Chip selected={value.mine} onClick={() => set({ mine: !value.mine, assignee: "" })}>Assigned to me</Chip>
      <Chip selected={value.overdue} onClick={() => set({ overdue: !value.overdue })}>Overdue</Chip>
      {filtersActive(value) && <button type="button" onClick={() => onChange(NO_FILTERS)} className="rounded px-1 text-[13px] text-[var(--link)] hover:underline">Clear filters</button>}
    </div>
  );
}
