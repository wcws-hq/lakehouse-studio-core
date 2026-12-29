// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useMemo, useRef, useState, type ReactNode } from "react";
import { Check, ChevronDown, Database, Search, Share2, SlidersHorizontal, X } from "lucide-react";
import { Button, IconButton, Input, Popover, buttonClass, cx, Chip } from "@/components/shell";
import { SOURCES, isFiltering, type Filters, type Listing, type ProviderEntry } from "./catalog";
import { Checkbox } from "./shared";

export type Patch = (p: Partial<Filters>) => void;

function toggle(list: string[], value: string, on: boolean): string[] {
  return on ? [...list, value] : list.filter((v) => v !== value);
}

const SOURCE_ICON: Record<string, ReactNode> = { open: <Database size={16} />, share: <Share2 size={16} /> };

function Dropdown({ label, count, width = 250, children }: { label: string; count: number; width?: number; children: ReactNode }) {
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLButtonElement>(null);
  return (
    <>
      <button ref={ref} type="button" aria-haspopup="listbox" aria-expanded={open} onClick={() => setOpen((o) => !o)}
        className={cx(buttonClass("default", "md", "gap-1.5 pr-2"), (open || count > 0) && "border-[var(--accent-line)] bg-[var(--accent-bg)] text-[var(--accent-text)]")}>
        {label}
        {count > 0 && <span className="rounded-full bg-[var(--accent)] px-1.5 text-[11px] font-semibold leading-4 text-[var(--accent-fg)]">{count}</span>}
        <ChevronDown size={16} className={cx("text-[var(--muted)] transition-transform", open && "rotate-180")} />
      </button>
      <Popover anchorRef={ref} open={open} onClose={() => setOpen(false)} style={{ width }} className="max-h-[420px] overflow-auto py-1">
        {children}
      </Popover>
    </>
  );
}

/** Search box, Source and Category dropdowns, Installed toggle: the row that sticks to the top while the page scrolls. */
export function FilterBar({ filters, patch, reset, categories }: {
  filters: Filters;
  patch: Patch;
  reset: () => void;
  categories: { name: string; count: number }[];
}) {
  const [draft, setDraft] = useState(filters.q);
  const [seen, setSeen] = useState(filters.q);
  const [catSearch, setCatSearch] = useState("");
  if (seen !== filters.q) { setSeen(filters.q); setDraft(filters.q); }
  const shownCategories = categories.filter((c) => c.name.toLowerCase().includes(catSearch.trim().toLowerCase()));

  return (
    <div className="sticky top-0 z-20 -mx-4 flex flex-wrap items-center gap-2 border-b border-[var(--divider)] bg-[color-mix(in_srgb,var(--bg)_88%,transparent)] px-4 py-3 backdrop-blur-md">
      <IconButton label="Show all filters" icon={<SlidersHorizontal />} active={filters.panel} tooltip={false} data-testid="filter-panel-toggle"
        onClick={() => patch({ panel: !filters.panel })} className="border border-[var(--control-border)]" />
      <Input value={draft} onChange={(e) => setDraft(e.target.value)} placeholder="Search data products, press Enter" aria-label="Search data products"
        onKeyDown={(e) => { if (e.key === "Enter") patch({ q: draft }); }}
        leading={<Search />} wrapperClassName="min-w-[200px] max-w-[447px] flex-1"
        trailing={draft ? <button type="button" aria-label="Clear search" onClick={() => { setDraft(""); patch({ q: "" }); }} className="flex rounded text-[var(--muted)] hover:text-[var(--text)]"><X size={14} /></button> : null} />
      <Dropdown label="Source" count={filters.source.length}>
        {SOURCES.map((s) => (
          <div key={s.value} className="px-3"><Checkbox checked={filters.source.includes(s.value)} onChange={(on) => patch({ source: toggle(filters.source, s.value, on) })}>
            <span className="text-[var(--muted)]">{SOURCE_ICON[s.value]}</span>{s.label}
          </Checkbox></div>
        ))}
      </Dropdown>
      <Dropdown label="Category" count={filters.category.length} width={260}>
        <div className="px-2 pb-1 pt-1">
          <Input value={catSearch} onChange={(e) => setCatSearch(e.target.value)} placeholder="Search" aria-label="Search categories" leading={<Search />} wrapperClassName="w-full" />
        </div>
        {shownCategories.map((c) => (
          <div key={c.name} className="px-3"><Checkbox checked={filters.category.includes(c.name)} onChange={(on) => patch({ category: toggle(filters.category, c.name, on) })}>
            {c.name}<span className="ml-auto text-[12px] text-[var(--muted)]">{c.count}</span>
          </Checkbox></div>
        ))}
        {shownCategories.length === 0 && <div className="px-3 py-2 text-[var(--muted)]">No categories</div>}
      </Dropdown>
      <Chip selected={filters.installed} icon={filters.installed ? <Check /> : undefined} onClick={() => patch({ installed: !filters.installed })}>Installed</Chip>
      {isFiltering(filters) && <Button variant="link" onClick={reset} className="ml-1">Reset filters</Button>}
    </div>
  );
}

function Group({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="border-b border-[var(--divider)] pb-3 pt-3 first:pt-0 last:border-0">
      <h4 className="mb-1 text-[12px] font-semibold uppercase tracking-[0.06em] text-[var(--muted)]">{title}</h4>
      {children}
    </section>
  );
}

function countBy<T>(items: T[], keys: (t: T) => string[]): Map<string, number> {
  const m = new Map<string, number>();
  for (const it of items) for (const k of keys(it)) m.set(k, (m.get(k) ?? 0) + 1);
  return m;
}

/** Left filter panel: Source, Providers, Category and Format, each with the number of products behind it. */
export function FilterPanel({ filters, patch, listings, providers }: { filters: Filters; patch: Patch; listings: Listing[]; providers: ProviderEntry[] }) {
  const [provSearch, setProvSearch] = useState("");
  const [allCategories, setAllCategories] = useState(false);
  const bySource = useMemo(() => countBy(listings, (l) => [l.kind]), [listings]);
  const byProvider = useMemo(() => countBy(listings, (l) => [l.providerId]), [listings]);
  const byCategory = useMemo(() => countBy(listings, (l) => l.categories), [listings]);
  const byFormat = useMemo(() => countBy(listings, (l) => [l.format]), [listings]);
  const provs = providers.filter((p) => byProvider.has(p.id) && p.name.toLowerCase().includes(provSearch.trim().toLowerCase())).sort((a, b) => a.name.localeCompare(b.name));
  const cats = [...byCategory.entries()].sort((a, b) => a[0].localeCompare(b[0]));
  const visibleCats = allCategories ? cats : cats.slice(0, 7);

  return (
    <aside aria-label="Filters" className="sticky top-[68px] max-h-[calc(100vh-160px)] w-[260px] shrink-0 self-start overflow-y-auto rounded-lg border border-[var(--line)] bg-[var(--panel)] p-4">
      <Group title="Source">
        {SOURCES.map((s) => (
          <Checkbox key={s.value} checked={filters.source.includes(s.value)} onChange={(on) => patch({ source: toggle(filters.source, s.value, on) })}>
            <span className="text-[var(--muted)]">{SOURCE_ICON[s.value]}</span>{s.label}<span className="ml-auto text-[12px] text-[var(--muted)]">{bySource.get(s.value) ?? 0}</span>
          </Checkbox>
        ))}
      </Group>
      <Group title="Providers">
        <Input value={provSearch} onChange={(e) => setProvSearch(e.target.value)} placeholder={`Search ${providers.length} providers`} aria-label="Search providers" leading={<Search />} wrapperClassName="mb-1 w-full" />
        <div className="max-h-[200px] overflow-y-auto">
          {provs.map((p) => (
            <Checkbox key={p.id} checked={filters.provider.includes(p.id)} onChange={(on) => patch({ provider: toggle(filters.provider, p.id, on) })}>
              <span className="truncate">{p.name}</span><span className="ml-auto text-[12px] text-[var(--muted)]">{byProvider.get(p.id)}</span>
            </Checkbox>
          ))}
          {provs.length === 0 && <div className="py-2 text-[var(--muted)]">No providers match</div>}
        </div>
      </Group>
      {cats.length > 0 && (
        <Group title="Category">
          {visibleCats.map(([name, n]) => (
            <Checkbox key={name} checked={filters.category.includes(name)} onChange={(on) => patch({ category: toggle(filters.category, name, on) })}>
              <span className="truncate">{name}</span><span className="ml-auto text-[12px] text-[var(--muted)]">{n}</span>
            </Checkbox>
          ))}
          {cats.length > 7 && <Button variant="link" onClick={() => setAllCategories((v) => !v)} className="mt-1">{allCategories ? "Show less" : "Show all"}</Button>}
        </Group>
      )}
      <Group title="Format">
        {[...byFormat.entries()].sort().map(([f, n]) => (
          <Checkbox key={f} checked={filters.format.includes(f)} onChange={(on) => patch({ format: toggle(filters.format, f, on) })}>
            <span className="uppercase">{f}</span><span className="ml-auto text-[12px] text-[var(--muted)]">{n}</span>
          </Checkbox>
        ))}
      </Group>
    </aside>
  );
}
