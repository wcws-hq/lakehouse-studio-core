// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState, type CSSProperties, type ReactNode } from "react";
import { AlertCircle, ArrowDownWideNarrow, ArrowUpNarrowWide, Check, ChevronDown, ChevronUp, Columns3, List, PanelTop, RefreshCw, SlidersHorizontal, Star, X } from "lucide-react";
import { ownerLabel } from "@/components/workspace/privacy";
import { Badge, Button, Chip, IconButton, Menu, Skeleton, cx, hueBg, hueColor, hueLine, HUES, type Column, type Hue, type MenuEntry } from "@/components/shell";

/** Native checkboxes pick up the theme through `accent-color` (globals.css), so the tick keeps its contrast in every theme. */
export const CHECK = "size-4 shrink-0 cursor-pointer rounded-[4px]";
const RADIO = "size-4 shrink-0 cursor-pointer";

export type SortDir = "asc" | "desc";
export type ViewMode = "list" | "detail";

/**
 * Keeps the flexible column of a fixed-layout Table (the one without a width) at least `min` px wide: the other columns' widths
 * (all in px) plus `min` become the table's minimum width, so a narrow screen scrolls the table sideways instead of squeezing that column away.
 */
export function TableMinWidth<T>({ columns, min, children }: { columns: Column<T>[]; min: number; children: ReactNode }) {
  const px = columns.reduce((sum, c) => sum + Number.parseInt(c.width ?? "0", 10), min);
  return <div className="[&_table]:min-w-[var(--table-min)]" style={{ "--table-min": `${px}px` } as CSSProperties}>{children}</div>;
}

/** Page body for Queries and Alerts: the list column, plus an optional details panel that sits beside it on wide screens. */
export function ListLayout({ children, panel }: { children: ReactNode; panel?: ReactNode }) {
  return (
    <div className="flex items-start gap-4 p-4">
      <div className="min-w-0 flex-1">{children}</div>
      {panel}
    </div>
  );
}

/** Search box and quick filters on the left, sort and view controls on the right. */
export function ListToolbar({ filters, controls }: { filters: ReactNode; controls: ReactNode }) {
  return (
    <div className="mb-3 flex flex-wrap items-center gap-2">
      {filters}
      <div className="ml-auto flex flex-wrap items-center gap-2">{controls}</div>
    </div>
  );
}

/** The first quick filter: opens the filter panel and shows how many filters are on. */
export function FilterToggle({ open, count, onToggle }: { open: boolean; count: number; onToggle: () => void }) {
  return (
    <Chip selected={open || count > 0} icon={<SlidersHorizontal />} onClick={onToggle}>
      Filters{count > 0 && <span className="rounded-full bg-[var(--accent)] px-1.5 text-[11px] font-semibold leading-4 text-[var(--accent-fg)]">{count}</span>}
    </Chip>
  );
}

/** Filter panel (248px) shown beside the table. */
export function FilterPanel({ children, onClear }: { children: ReactNode; onClear?: () => void }) {
  return (
    <aside aria-label="Filters" className="ls-pop w-[248px] shrink-0 self-start rounded-xl border border-[var(--line)] bg-[var(--panel)] p-4 shadow-[var(--shadow-card)]">
      <div className="mb-3 flex items-center justify-between">
        <h2 className="font-semibold">Filters</h2>
        {onClear && <Button variant="link" onClick={onClear}>Clear all</Button>}
      </div>
      <div className="flex flex-col">{children}</div>
    </aside>
  );
}

export function FilterSection({ title, children, first }: { title: string; children: ReactNode; first?: boolean }) {
  const [open, setOpen] = useState(true);
  return (
    <section className={cx("pb-3", first ? "" : "border-t border-[var(--divider)] pt-3")}>
      <button type="button" onClick={() => setOpen(!open)} aria-expanded={open}
        className="flex h-6 w-full cursor-pointer items-center justify-between text-[12px] font-semibold uppercase tracking-wide text-[var(--muted)] hover:text-[var(--text)]">
        {title}
        {open ? <ChevronUp size={14} /> : <ChevronDown size={14} />}
      </button>
      {open && <div className="mt-2 flex flex-col gap-1">{children}</div>}
    </section>
  );
}

export function CheckRow({ checked, onChange, children }: { checked: boolean; onChange: (v: boolean) => void; children: ReactNode }) {
  return (
    <label className="flex min-h-7 cursor-pointer items-center gap-2 rounded-md px-1 hover:bg-[var(--hover)]">
      <input type="checkbox" checked={checked} onChange={(e) => onChange(e.target.checked)} className={CHECK} />
      <span className="flex min-w-0 items-center gap-2 [&_svg]:size-4 [&_svg]:text-[var(--muted)]">{children}</span>
    </label>
  );
}

export function RadioRow({ checked, onChange, children }: { checked: boolean; onChange: () => void; children: ReactNode }) {
  return (
    <label className="flex min-h-7 cursor-pointer items-center gap-2 rounded-md px-1 hover:bg-[var(--hover)]">
      <input type="radio" checked={checked} onChange={onChange} onClick={() => { if (checked) onChange(); }} className={RADIO} />
      <span>{children}</span>
    </label>
  );
}

export function SortMenu<K extends string>({ options, value, dir, onChange }: {
  options: { value: K; label: string; fixedDirection?: boolean }[]; value: K; dir: SortDir; onChange: (v: K, dir: SortDir) => void;
}) {
  const current = options.find((o) => o.value === value);
  const items: MenuEntry[] = options.map((o) => ({
    label: o.label,
    icon: o.value === value ? (o.fixedDirection || dir === "desc" ? <ArrowDownWideNarrow /> : <ArrowUpNarrowWide />) : <span className="size-4" />,
    onSelect: () => onChange(o.value, o.value === value && !o.fixedDirection ? (dir === "asc" ? "desc" : "asc") : o.value === value ? dir : o.value === "name" ? "asc" : "desc"),
  }));
  return (
    <Menu align="end" width={200} items={items}
      trigger={<Button iconRight={<ChevronDown className="text-[var(--muted)]" />} aria-label="Sort by"><span className="text-[var(--muted)]">Sort</span>{current?.label}</Button>} />
  );
}

export function ViewMenu({ value, onChange }: { value: ViewMode; onChange: (v: ViewMode) => void }) {
  const entry = (mode: ViewMode, label: string, icon: ReactNode): MenuEntry => ({
    label, icon, trailing: value === mode ? <Check size={14} className="text-[var(--accent-text)]" /> : undefined, onSelect: () => onChange(mode),
  });
  return (
    <Menu align="end" width={150} items={[entry("list", "List", <List />), entry("detail", "Detail", <PanelTop />)]}
      trigger={<Button icon={value === "list" ? <List /> : <PanelTop />} iconRight={<ChevronDown className="text-[var(--muted)]" />} aria-label="View">{value === "list" ? "List" : "Detail"}</Button>} />
  );
}

/** Column picker for the header cell of the actions column. */
export function ColumnMenu({ columns, visible, onChange }: { columns: { key: string; label: string }[]; visible: string[]; onChange: (v: string[]) => void }) {
  const items: MenuEntry[] = columns.map((c) => ({
    label: c.label,
    icon: visible.includes(c.key) ? <Check /> : <span className="size-4" />,
    onSelect: () => onChange(visible.includes(c.key) ? visible.filter((k) => k !== c.key) : columns.map((x) => x.key).filter((k) => k === c.key || visible.includes(k))),
  }));
  return <Menu align="end" width={200} items={[{ type: "label", label: "Columns" }, ...items]} trigger={<IconButton label="Select columns" icon={<Columns3 />} size="sm" tooltip={false} />} />;
}

/** 24px icon button that appears while its table row is hovered or focused; `pinned` keeps it visible (a favorited star). */
export const ROW_REVEAL = "opacity-0 group-hover/row:opacity-100 group-focus-within/row:opacity-100 focus-visible:opacity-100 data-[pinned=true]:opacity-100";
export function RowButton({ label, icon, onClick, pinned }: { label: string; icon: ReactNode; onClick: () => void; pinned?: boolean }) {
  return (
    <IconButton label={label} icon={icon} size="sm" data-pinned={pinned ? "true" : undefined}
      onClick={(e) => { e.stopPropagation(); onClick(); }} className={ROW_REVEAL} />
  );
}

/** Star icon for a favorite toggle: filled in amber while on. */
export function FavoriteStar({ on }: { on: boolean }) {
  return <Star className={on ? "fill-[var(--warn)] text-[var(--warn)]" : ""} />;
}

const AVATAR: Hue[] = HUES;
const hash = (s: string) => { let h = 0; for (const ch of s) h = (h * 31 + (ch.codePointAt(0) ?? 0)) | 0; return Math.abs(h); };

/** Round initial in a hue picked from the name, then the name. */
export function OwnerCell({ owner: raw }: { owner: string }) {
  const owner = ownerLabel(raw);
  const hue = AVATAR[hash(owner) % AVATAR.length];
  return (
    <span className="inline-flex max-w-full items-center gap-2 align-middle">
      <span aria-hidden className="inline-flex size-5 shrink-0 items-center justify-center rounded-full text-[11px] font-semibold uppercase" style={{ color: hueColor(hue), background: hueBg(hue), boxShadow: `inset 0 0 0 1px ${hueLine(hue)}` }}>
        {owner.slice(0, 1)}
      </span>
      <span className="truncate">{owner}</span>
    </span>
  );
}

const TAG_TONES = ["info", "violet", "cyan"] as const;

/** Tags as tinted badges; past `max` the rest collapse into a "+N" badge whose tooltip lists them. `wrap` lets them flow over several lines. */
export function TagBadges({ tags, max = 3, wrap }: { tags: string[]; max?: number; wrap?: boolean }) {
  if (tags.length === 0) return <span className="text-[var(--faint)]">No tags</span>;
  return (
    <span className={cx("flex min-w-0 items-center gap-1", wrap && "flex-wrap")}>
      {tags.slice(0, max).map((t) => <Badge key={t} tone={TAG_TONES[hash(t) % TAG_TONES.length]} className={cx("min-w-0 shrink", !wrap && "max-w-[110px]")}><span className="truncate">{t}</span></Badge>)}
      {tags.length > max && <span title={tags.slice(max).join(", ")}><Badge>+{tags.length - max}</Badge></span>}
    </span>
  );
}

/** Failed-to-load banner with a retry. */
export function LoadError({ message, onRetry }: { message: string; onRetry: () => void }) {
  return (
    <div role="alert" className="mb-3 flex items-center gap-3 rounded-lg border border-[var(--accent-6-line)] bg-[var(--err-bg)] px-3 py-2 text-[var(--err)]">
      <AlertCircle size={16} className="shrink-0" />
      <span className="min-w-0 flex-1 [overflow-wrap:anywhere]">{message}</span>
      <Button size="sm" icon={<RefreshCw />} onClick={onRetry}>Retry</Button>
    </div>
  );
}

/** Placeholder cards for the Detail view while the first listing loads. */
export function CardSkeletons({ count = 4 }: { count?: number }) {
  return (
    <div role="status" aria-label="Loading" className="flex flex-col gap-3">
      {Array.from({ length: count }, (_, i) => (
        <div key={i} className="rounded-xl border border-[var(--line)] bg-[var(--panel)] p-4">
          <Skeleton className="h-4 w-1/3" />
          <Skeleton className="mt-3 h-3 w-4/5" />
          <Skeleton className="mt-2 h-3 w-1/2" />
        </div>
      ))}
    </div>
  );
}

/** Label and value rows for the details panels. */
export function Facts({ children, labelWidth = 84 }: { children: ReactNode; labelWidth?: number }) {
  return <dl className="grid gap-x-3 gap-y-2.5" style={{ gridTemplateColumns: `${labelWidth}px minmax(0, 1fr)` }}>{children}</dl>;
}
export function Fact({ label, children }: { label: string; children: ReactNode }) {
  return (
    <>
      <dt className="text-[var(--muted)]">{label}</dt>
      <dd className="min-w-0 [overflow-wrap:anywhere]">{children}</dd>
    </>
  );
}

/**
 * Details panel for the selected row. Beside the list from 1280px up; below that it floats over the page so the table keeps its width.
 */
export function DetailsPanel({ label, heading, menu, onClose, children }: { label: string; heading: string; menu?: ReactNode; onClose: () => void; children: ReactNode }) {
  return (
    <aside aria-label={label}
      className={cx("ls-pop fixed bottom-3 right-3 top-14 z-40 w-[340px] overflow-auto rounded-xl border border-[var(--line-strong)] bg-[var(--panel)] p-4 shadow-[var(--shadow-menu)]",
        "xl:sticky xl:bottom-auto xl:right-auto xl:top-4 xl:z-auto xl:max-h-[calc(100vh-88px)] xl:w-[320px] xl:shrink-0 xl:self-start xl:border-[var(--line)] xl:shadow-[var(--shadow-card)]")}>
      <div className="flex items-center justify-between">
        <h2 className="text-[12px] font-semibold uppercase tracking-wide text-[var(--muted)]">{heading}</h2>
        <div className="-mr-1.5 flex items-center">
          {menu}
          <IconButton label="Close details" icon={<X />} size="sm" onClick={onClose} />
        </div>
      </div>
      {children}
    </aside>
  );
}

export function PanelSection({ title, action, children }: { title: string; action?: ReactNode; children: ReactNode }) {
  return (
    <section className="mt-5">
      <div className="mb-2 flex items-center justify-between">
        <h3 className="font-semibold">{title}</h3>
        {action}
      </div>
      {children}
    </section>
  );
}
