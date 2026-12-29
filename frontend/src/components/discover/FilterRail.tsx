// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { ChevronUp, Search } from "lucide-react";
import { useState } from "react";
import { cx, hueColor } from "@/components/shell";
import { AssetIcon, TYPE_HUE, TYPE_ORDER, TYPE_PLURAL } from "./bits";
import { CheckRow, Radio } from "./fields";
import { buildQuery, type Parsed } from "./query";
import type { Domain, Facets } from "./types";

function Group({ title, count, onClear, children }: { title: string; count?: number; onClear?: () => void; children: React.ReactNode }) {
  const [open, setOpen] = useState(true);
  return (
    <div className="border-b border-[var(--divider)] py-3">
      <div className="flex h-5 items-center justify-between">
        <button type="button" aria-expanded={open} onClick={() => setOpen((o) => !o)} className="flex min-w-0 flex-1 cursor-pointer items-center justify-between pr-1 text-[13px] font-semibold leading-5 hover:text-[var(--accent-text)]">
          <span>{title}{count ? <span className="ml-1.5 rounded-full bg-[var(--accent-bg)] px-1.5 text-[11px] text-[var(--accent-text)]">{count}</span> : null}</span>
          <ChevronUp size={16} className={cx("text-[var(--muted)] transition-transform", !open && "rotate-180")} />
        </button>
        {onClear && count ? <button type="button" onClick={onClear} className="ml-2 h-5 cursor-pointer px-1 text-[13px] text-[var(--link)] hover:underline">Clear</button> : null}
      </div>
      {open && <div className="pt-2">{children}</div>}
    </div>
  );
}

function Filter({ placeholder, items, onPick }: { placeholder: string; items: { value: string; label: string; count?: number }[]; onPick: (v: string) => void }) {
  const [q, setQ] = useState("");
  const shown = items.filter((i) => i.label.toLowerCase().includes(q.toLowerCase())).slice(0, 8);
  return (
    <div>
      <span className="flex h-8 items-center gap-2 rounded border border-[var(--control-border)] bg-[var(--surface-2)] px-2 transition-[border-color,box-shadow] hover:border-[var(--muted)] focus-within:border-[var(--accent)] focus-within:shadow-[0_0_0_3px_var(--ring)]"><Search size={14} className="text-[var(--muted)]" />
        <input value={q} onChange={(e) => setQ(e.target.value)} placeholder={placeholder} aria-label={placeholder} className="h-full min-w-0 flex-1 bg-transparent text-[13px] outline-none placeholder:text-[var(--faint)]" /></span>
      {(q || items.length > 0) && (
        <ul className="mt-1.5">
          {shown.map((i) => <li key={i.value}><button type="button" onClick={() => onPick(i.value)} className="flex h-7 w-full cursor-pointer items-center justify-between rounded px-1 text-left text-[13px] hover:bg-[var(--hover)]"><span className="truncate">{i.label}</span>{i.count != null && <span className="ml-2 text-[var(--muted)]">{i.count}</span>}</button></li>)}
          {shown.length === 0 && <li className="px-1 py-1 text-[var(--muted)]">No matches</li>}
        </ul>
      )}
    </div>
  );
}

const MODIFIED = [{ days: 1, label: "Within 24 hours" }, { days: 7, label: "Within 7 days" }, { days: 30, label: "Within 30 days" }];

/** Left facet rail: type, owner, location, status, tags, domains, last modified. Counts come from the current search. */
export default function FilterRail({ parsed, facets, domains, onQuery }: { parsed: Parsed; facets: Facets | null; domains: Domain[]; onQuery: (q: string) => void }) {
  const set = (p: Partial<Parsed>) => onQuery(buildQuery({ ...parsed, ...p }));
  const [showAllTypes, setShowAllTypes] = useState(false);
  const counts = new Map((facets?.types ?? []).map((t) => [t.value, t.count]));
  const types = TYPE_ORDER.filter((t) => showAllTypes || ["table", "notebook", "job", "dashboard", "query", "view"].includes(t) || parsed.type === t);
  return (
    <aside aria-label="Filters" className="w-[260px] shrink-0 pr-5">
      <Group title="Type" count={parsed.type ? 1 : 0} onClear={() => set({ type: "" })}>
        {types.map((t) => <Radio key={t} checked={parsed.type === t} label={TYPE_PLURAL[t]} icon={<span style={{ color: hueColor(TYPE_HUE[t]) }} className="inline-flex"><AssetIcon type={t} /></span>} onClick={() => set({ type: parsed.type === t ? "" : t })} trailing={counts.has(t) ? <span className="text-[var(--muted)]">{counts.get(t)}</span> : null} />)}
        {!showAllTypes && <button type="button" onClick={() => setShowAllTypes(true)} className="mt-1 h-5 cursor-pointer text-[13px] text-[var(--link)] hover:underline">Show all</button>}
      </Group>
      <Group title="Owner" count={parsed.owner ? 1 : 0} onClear={() => set({ owner: "" })}>
        <CheckRow checked={parsed.owner === "me"} label="Me" onChange={() => set({ owner: parsed.owner === "me" ? "" : "me" })} />
        <Filter placeholder="Search users" items={(facets?.owners ?? []).map((o) => ({ value: o.value, label: o.value, count: o.count }))} onPick={(v) => set({ owner: v })} />
        {parsed.owner && parsed.owner !== "me" && <p className="mt-1 text-[var(--muted)]">Owner: {parsed.owner}</p>}
      </Group>
      <Group title="Location" count={parsed.schema ? 1 : 0} onClear={() => set({ schema: "" })}>
        <Filter placeholder="Select location" items={(facets?.schemas ?? []).map((s) => ({ value: s.value, label: s.value, count: s.count }))} onPick={(v) => set({ schema: v })} />
        {parsed.schema && <p className="mt-1 text-[var(--muted)]">Schema: {parsed.schema}</p>}
      </Group>
      <Group title="Status" count={(parsed.certified ? 1 : 0) + (parsed.favorite ? 1 : 0)} onClear={() => set({ certified: false, favorite: false })}>
        <CheckRow checked={parsed.certified} label="Certified" onChange={() => set({ certified: !parsed.certified })} />
        <CheckRow checked={parsed.favorite} label="Favorite" onChange={() => set({ favorite: !parsed.favorite })} />
      </Group>
      <Group title="Tags" count={parsed.tag ? 1 : 0} onClear={() => set({ tag: "" })}>
        <Filter placeholder="Search tags" items={(facets?.tags ?? []).map((t) => ({ value: t.value, label: t.value, count: t.count }))} onPick={(v) => set({ tag: v })} />
        {parsed.tag && <p className="mt-1 text-[var(--muted)]">Tag: {parsed.tag}</p>}
      </Group>
      <Group title="Last Modified" count={parsed.modified ? 1 : 0} onClear={() => set({ modified: 0 })}>
        {MODIFIED.map((m) => <Radio key={m.days} checked={parsed.modified === m.days} label={m.label} onClick={() => set({ modified: parsed.modified === m.days ? 0 : m.days })} />)}
      </Group>
      <Group title="Domains" count={parsed.domain ? 1 : 0} onClear={() => set({ domain: "" })}>
        <Filter placeholder={`Search ${domains.length} ${domains.length === 1 ? "Domain" : "Domains"}`} items={domains.map((d) => ({ value: d.name, label: d.name, count: d.asset_count }))} onPick={(v) => set({ domain: v })} />
        {parsed.domain && <p className="mt-1 text-[var(--muted)]">Domain: {parsed.domain}</p>}
      </Group>
    </aside>
  );
}
