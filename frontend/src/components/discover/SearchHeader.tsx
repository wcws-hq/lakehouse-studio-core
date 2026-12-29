// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { BadgeCheck, ChevronDown, ChevronLeft, ChevronRight, LayoutDashboard, NotebookText, Search, SlidersHorizontal, Star, Table2, Workflow, X } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { Button, Chip, Popover, cx, hueColor } from "@/components/shell";
import { AssetIcon, DomainTile, TYPE_HUE, TYPE_PLURAL } from "./bits";
import { buildQuery, type Parsed } from "./query";
import type { Domain } from "./types";

const tint = (type: string, icon: React.ReactNode) => <span style={{ color: hueColor(TYPE_HUE[type]) }} className="inline-flex">{icon}</span>;
const PRIMARY_TYPES = [
  { type: "notebook", icon: tint("notebook", <NotebookText />) }, { type: "table", icon: tint("table", <Table2 />) },
  { type: "job", icon: tint("job", <Workflow />) }, { type: "dashboard", icon: tint("dashboard", <LayoutDashboard />) },
];
const MORE_TYPES = ["view", "column", "dbt_model", "query", "vyx", "docintel_project", "docintel_schema", "docintel_taxonomy", "docintel_policy"];

const PILL = "inline-flex h-8 shrink-0 cursor-pointer items-center gap-2 whitespace-nowrap rounded-full border bg-transparent pl-3 pr-2 text-[13px] hover:bg-[var(--hover)]";
const PILL_ON = "border-[var(--accent-line)] bg-[var(--accent-bg)] text-[var(--accent-text)] shadow-[0_0_16px_-8px_var(--accent)]";
const PILL_OFF = "border-[var(--control-border)] hover:border-[var(--muted)]";

function PillMenu({ label, active, children, width = 280, ariaLabel }: { label: string; active?: boolean; ariaLabel: string; width?: number; children: (close: () => void) => React.ReactNode }) {
  const [open, setOpen] = useState(false);
  const anchor = useRef<HTMLButtonElement>(null);
  return (
    <>
      <button ref={anchor} type="button" aria-haspopup="listbox" aria-expanded={open} aria-label={ariaLabel} onClick={() => setOpen((o) => !o)}
        className={cx(PILL, active || open ? PILL_ON : PILL_OFF)}>
        {label}<ChevronDown size={16} className="text-[var(--muted)]" />
      </button>
      <Popover anchorRef={anchor} open={open} onClose={() => setOpen(false)} style={{ width }} className="py-1">{children(() => setOpen(false))}</Popover>
    </>
  );
}

function SearchList<T>({ items, label, placeholder, empty, onPick, render }: { items: T[]; label: (t: T) => string; placeholder: string; empty: string; onPick: (t: T) => void; render: (t: T) => React.ReactNode }) {
  const [q, setQ] = useState("");
  const shown = items.filter((i) => label(i).toLowerCase().includes(q.toLowerCase()));
  return (
    <div>
      <div className="px-2 pb-1 pt-1">
        <span className="flex h-8 items-center gap-2 rounded border border-[var(--accent)] bg-[var(--surface-2)] px-2 shadow-[0_0_0_3px_var(--ring)]"><Search size={16} className="text-[var(--muted)]" />
          <input autoFocus value={q} onChange={(e) => setQ(e.target.value)} placeholder={placeholder} aria-label={placeholder} className="h-full min-w-0 flex-1 bg-transparent text-[13px] outline-none placeholder:text-[var(--faint)]" /></span>
      </div>
      <div className="max-h-[280px] overflow-auto" role="listbox">
        {shown.length === 0 && <div className="px-3 py-2 text-center text-[var(--muted)]">{empty}</div>}
        {shown.map((t) => <button key={label(t)} type="button" role="option" aria-selected={false} onClick={() => onPick(t)} className="flex h-8 w-full cursor-pointer items-center gap-2 px-3 text-left hover:bg-[var(--hover)]">{render(t)}</button>)}
      </div>
    </div>
  );
}

function SearchBox({ q, onQuery }: { q: string; onQuery: (q: string) => void }) {
  const [draft, setDraft] = useState(q);
  return (
    <form role="search" onSubmit={(e) => { e.preventDefault(); onQuery(draft.trim()); }}>
      <div className="flex h-12 items-center gap-1 rounded-xl border border-[var(--control-border)] bg-[var(--surface-2)] pl-3 pr-2 shadow-[var(--shadow-card)] transition-[border-color,box-shadow] hover:border-[var(--muted)] focus-within:border-[var(--accent)] focus-within:shadow-[0_0_0_3px_var(--ring)] focus-within:hover:border-[var(--accent)]">
        <Search size={18} className="mx-1.5 shrink-0 text-[var(--muted)]" />
        <input value={draft} onChange={(e) => setDraft(e.target.value)} placeholder="Search tables, notebooks, dashboards, jobs and more" aria-label="Search across assets"
          className="h-8 min-w-0 flex-1 bg-transparent text-[14px] outline-none placeholder:text-[var(--faint)]" />
        {draft && <button type="button" aria-label="Clear search" onClick={() => { setDraft(""); onQuery(""); }} className="grid size-8 cursor-pointer place-items-center rounded-full text-[var(--muted)] hover:bg-[var(--hover)] hover:text-[var(--text)]"><X size={16} /></button>}
        <Button type="submit" variant="primary" icon={<Search />}>Search</Button>
      </div>
    </form>
  );
}

/** Row of chips that scrolls sideways with arrow buttons when it does not fit. */
function ChipScroller({ children }: { children: React.ReactNode }) {
  const ref = useRef<HTMLDivElement>(null);
  const [edge, setEdge] = useState({ left: false, right: false });
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    const update = () => setEdge({ left: el.scrollLeft > 4, right: el.scrollLeft + el.clientWidth < el.scrollWidth - 4 });
    update();
    const ro = new ResizeObserver(update);
    ro.observe(el);
    el.addEventListener("scroll", update);
    return () => { ro.disconnect(); el.removeEventListener("scroll", update); };
  }, []);
  const by = (d: number) => ref.current?.scrollBy({ left: d, behavior: "smooth" });
  const arrow = "absolute top-0.5 z-10 grid size-8 cursor-pointer place-items-center rounded-full border border-[var(--line-strong)] bg-[var(--surface-3)] text-[var(--text)] hover:bg-[var(--surface-4)]";
  return (
    <div className="relative mt-3">
      <div ref={ref} className="flex h-10 items-center gap-2 overflow-x-auto py-0.5 [scrollbar-width:none]" role="toolbar" aria-label="Filters">{children}</div>
      {edge.left && <button type="button" aria-label="Scroll left" onClick={() => by(-300)} className={`${arrow} left-0`}><ChevronLeft size={16} /></button>}
      {edge.right && <button type="button" aria-label="Scroll right" onClick={() => by(300)} className={`${arrow} right-0`}><ChevronRight size={16} /></button>}
    </div>
  );
}

export default function SearchHeader({ q, parsed, domains, results, railOpen, activeCount, onToggleRail, onQuery }: {
  q: string; parsed: Parsed; domains: Domain[]; results: boolean; railOpen: boolean; activeCount: number;
  onToggleRail: () => void; onQuery: (q: string) => void;
}) {
  const set = (p: Partial<Parsed>) => onQuery(buildQuery({ ...parsed, ...p }));
  const typeChips = parsed.type ? PRIMARY_TYPES.filter((t) => t.type === parsed.type) : PRIMARY_TYPES;
  const typeActive = !!parsed.type;
  const extraType = parsed.type && !PRIMARY_TYPES.some((t) => t.type === parsed.type);

  return (
    <div className="shrink-0 px-8">
      <div className={cx("mx-auto max-w-[1136px]", results && "pt-5")}>
        <SearchBox key={q} q={q} onQuery={onQuery} />
        <ChipScroller>
          <button type="button" aria-label="Show all filters" aria-pressed={railOpen} onClick={onToggleRail}
            className={cx(PILL, "px-3", railOpen ? PILL_ON : PILL_OFF)}>
            <SlidersHorizontal size={16} className={railOpen ? "" : "text-[var(--muted)]"} />
            {activeCount > 0 && <span aria-label={`${activeCount} filters applied`} className="min-w-5 rounded-full bg-[var(--accent)] px-1.5 text-center text-[12px] font-semibold leading-5 text-[var(--accent-fg)]">{activeCount}</span>}
          </button>
          {typeChips.map((t) => (
            <Chip key={t.type} selected={parsed.type === t.type} icon={t.icon} className="shrink-0" onClick={() => set({ type: parsed.type === t.type ? "" : t.type })}>
              {TYPE_PLURAL[t.type]}{parsed.type === t.type && <X size={14} aria-label={`Remove ${TYPE_PLURAL[t.type]} filter`} />}
            </Chip>
          ))}
          {extraType && <Chip selected icon={<AssetIcon type={parsed.type} />} className="shrink-0" onClick={() => set({ type: "" })}>{TYPE_PLURAL[parsed.type] ?? parsed.type}<X size={14} aria-label="Remove type filter" /></Chip>}
          {!typeActive && (
            <PillMenu label="More types" ariaLabel="More types, no option selected" width={248}>
              {(close) => <SearchList items={MORE_TYPES} label={(t) => TYPE_PLURAL[t]} placeholder="Search types" empty="No types found" onPick={(t) => { close(); set({ type: t }); }} render={(t) => <><AssetIcon type={t} className="text-[var(--muted)]" />{TYPE_PLURAL[t]}</>} />}
            </PillMenu>
          )}
          <PillMenu label={parsed.domain ? `Domain: ${parsed.domain}` : "Domain"} active={!!parsed.domain} ariaLabel="Domain filter" width={300}>
            {(close) => (
              <>
                {parsed.domain && <button type="button" onClick={() => { close(); set({ domain: "" }); }} className="flex h-8 w-full cursor-pointer items-center gap-2 px-3 text-left text-[var(--link)] hover:bg-[var(--hover)]">Clear domain filter</button>}
                <SearchList items={domains} label={(d) => d.name} placeholder="Search" empty="No results found" onPick={(d) => { close(); set({ domain: d.name }); }} render={(d) => <><DomainTile icon={d.icon} color={d.color} size={20} />{d.name}</>} />
              </>
            )}
          </PillMenu>
          <Chip className="shrink-0" selected={parsed.owner === "me"} onClick={() => set({ owner: parsed.owner === "me" ? "" : "me" })}>Owned by me</Chip>
          {results && <Chip className="shrink-0" selected={parsed.modified === 7} onClick={() => set({ modified: parsed.modified === 7 ? 0 : 7 })}>Modified this week</Chip>}
          <Chip className="shrink-0" selected={parsed.favorite} icon={<Star />} onClick={() => set({ favorite: !parsed.favorite })}>Favorites</Chip>
          <Chip className="shrink-0" selected={parsed.certified} icon={<BadgeCheck className={parsed.certified ? "" : "text-[var(--accent-4)]"} />} onClick={() => set({ certified: !parsed.certified })}>Certified</Chip>
          {results && activeCount > 0 && <button type="button" onClick={() => onQuery(parsed.text)} className="inline-flex h-8 shrink-0 cursor-pointer items-center whitespace-nowrap rounded-full px-3 text-[13px] text-[var(--link)] hover:bg-[var(--hover)]">Reset filters</button>}
        </ChipScroller>
      </div>
    </div>
  );
}
