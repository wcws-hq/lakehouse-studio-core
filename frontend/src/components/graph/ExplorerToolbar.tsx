// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Download, Filter, Flame, Network, Route, X } from "lucide-react";
import { useRef, useState } from "react";
import { Button, Chip, Menu, Popover, Select } from "@/components/shell";
import AssetPicker from "./AssetPicker";
import type { LayoutKind } from "./layout";
import type { Facets, GraphNode, Meta } from "./types";
import type { Mode } from "./viewTypes";

export type Filters = { kinds: string[]; domain: string; tag: string; certified: string };

type Props = {
  meta: Meta;
  facets: Facets | null;
  mode: Mode;
  onMode: (m: Mode) => void;
  focusName: string | null;
  toName: string | null;
  onFocus: (n: GraphNode | null) => void;
  onTo: (n: GraphNode) => void;
  filters: Filters;
  kindsChosen: boolean;
  onFilters: (patch: Partial<Filters> | "reset") => void;
  depth: number;
  onDepth: (d: number) => void;
  direction: "both" | "up" | "down";
  onDirection: (d: "both" | "up" | "down") => void;
  layout: LayoutKind;
  onLayout: (l: LayoutKind) => void;
  columns: string[];
  column: string | null;
  onColumn: (c: string | null) => void;
  change: string;
  onChange: (c: string) => void;
  onExport: (type: "png" | "json") => void;
  canExport: boolean;
};

const MODES: { value: Mode; label: string; icon: typeof Network }[] = [
  { value: "explore", label: "Explore", icon: Network }, { value: "path", label: "Find path", icon: Route }, { value: "impact", label: "Impact", icon: Flame },
];

function KindFilter({ meta, filters, chosen, onFilters }: { meta: Meta; filters: Filters; chosen: boolean; onFilters: Props["onFilters"] }) {
  const [open, setOpen] = useState(false);
  const anchor = useRef<HTMLDivElement>(null);
  const toggle = (k: string) => onFilters({ kinds: filters.kinds.includes(k) ? filters.kinds.filter((x) => x !== k) : [...filters.kinds, k] });
  return (
    <div ref={anchor}>
      <Button icon={<Filter />} onClick={() => setOpen((o) => !o)} aria-expanded={open}>Types{chosen ? ` (${filters.kinds.length})` : ""}</Button>
      <Popover anchorRef={anchor} open={open} onClose={() => setOpen(false)} className="w-[420px] p-3" label="Entity types">
        <div className="mb-2 flex items-center justify-between text-[12px] text-[var(--muted)]">
          <span>Show these kinds of entity</span>
          <span className="flex gap-3"><button type="button" onClick={() => onFilters({ kinds: meta.default_kinds })} className="cursor-pointer text-[var(--link)] hover:underline">Assets</button>
            <button type="button" onClick={() => onFilters({ kinds: meta.kinds.map((k) => k.value) })} className="cursor-pointer text-[var(--link)] hover:underline">Everything</button></span>
        </div>
        <div className="flex flex-wrap gap-1.5">
          {meta.kinds.map((k) => <Chip key={k.value} selected={filters.kinds.includes(k.value)} onClick={() => toggle(k.value)} className="!h-7 !px-2.5 !text-[12px]">{k.label}</Chip>)}
        </div>
      </Popover>
    </div>
  );
}

/** Search, mode, filters, layout and export controls above the canvas. */
export default function ExplorerToolbar(p: Props) {
  const withFocus = !!p.focusName;
  const opt = (rows: { value: string; count: number }[] | undefined, any: string) => [{ value: "", label: any }, ...(rows ?? []).map((r) => ({ value: r.value, label: `${r.value} (${r.count})` }))];
  return (
    <div className="flex shrink-0 flex-col gap-2 border-b border-[var(--divider)] px-4 py-2.5">
      <div className="flex flex-wrap items-center gap-2">
        <div role="group" aria-label="Mode" className="flex gap-1">
          {MODES.map((m) => <Chip key={m.value} selected={p.mode === m.value} icon={<m.icon />} onClick={() => p.onMode(m.value)}>{m.label}</Chip>)}
        </div>
        <AssetPicker label={p.mode === "path" ? "From asset" : "Find an asset"} placeholder={p.mode === "path" ? "From asset" : "Search assets"} valueName={p.focusName} onPick={(n) => p.onFocus(n)} />
        {p.mode === "path" && <AssetPicker label="To asset" placeholder="To asset" valueName={p.toName} onPick={p.onTo} />}
        {p.mode === "impact" && withFocus && p.columns.length > 0 && (
          <Select aria-label="Column to change" className="!min-w-[180px]" value={p.column ?? ""} onChange={(v) => p.onColumn(v || null)} options={[{ value: "", label: "Whole asset" }, ...p.columns.map((c) => ({ value: c, label: c }))]} />
        )}
        {p.mode === "impact" && withFocus && (
          <Select aria-label="Change to simulate" className="!min-w-[150px]" value={p.change} onChange={p.onChange} options={p.meta.changes.map((c) => ({ value: c.value, label: c.label }))} />
        )}
        {withFocus && <Button variant="ghost" icon={<X />} onClick={() => p.onFocus(null)}>Clear selection</Button>}
        <span className="flex-1" />
        <Select<LayoutKind> aria-label="Layout" className="!min-w-[150px]" value={p.layout} onChange={p.onLayout}
          options={[{ value: "flow", label: "Layout: Flow" }, { value: "force", label: "Layout: Force" }, { value: "clusters", label: "Layout: Clusters" }]} />
        <Menu align="end" trigger={<Button icon={<Download />} disabled={!p.canExport}>Export</Button>} disabled={!p.canExport}
          items={[{ label: "Image (PNG)", onSelect: () => p.onExport("png") }, { label: "Data (JSON)", onSelect: () => p.onExport("json") }]} />
      </div>
      {p.mode === "explore" && (
        <div className="flex flex-wrap items-center gap-2">
          <KindFilter meta={p.meta} filters={p.filters} chosen={p.kindsChosen} onFilters={p.onFilters} />
          {withFocus ? (
            <>
              <Select<string> aria-label="Direction" className="!min-w-[190px]" value={p.direction} onChange={(v) => p.onDirection(v as Props["direction"])}
                options={[{ value: "both", label: "Up and downstream" }, { value: "up", label: "Upstream (built from)" }, { value: "down", label: "Downstream (used by)" }]} />
              <Select<string> aria-label="Depth" className="!min-w-[110px]" value={String(p.depth)} onChange={(v) => p.onDepth(Number(v))} options={[1, 2, 3, 4].map((d) => ({ value: String(d), label: `Depth: ${d}` }))} />
            </>
          ) : (
            <>
              <Select<string> aria-label="Domain" className="!min-w-[160px]" value={p.filters.domain} onChange={(v) => p.onFilters({ domain: v })} options={opt(p.facets?.domains, "Any domain")} />
              <Select<string> aria-label="Tag" className="!min-w-[150px]" value={p.filters.tag} onChange={(v) => p.onFilters({ tag: v })} options={opt(p.facets?.tags, "Any tag")} />
              <Select<string> aria-label="Certification" className="!min-w-[160px]" value={p.filters.certified} onChange={(v) => p.onFilters({ certified: v })}
                options={[{ value: "", label: "Any certification" }, { value: "yes", label: `Certified${p.facets ? ` (${p.facets.certified})` : ""}` }, { value: "no", label: "Not certified" }]} />
            </>
          )}
          {(p.kindsChosen || p.filters.domain || p.filters.tag || p.filters.certified) && <Button variant="link" onClick={() => p.onFilters("reset")}>Reset filters</Button>}
        </div>
      )}
      <span className="sr-only">Double click an asset to open it. Use the plus badge on an asset to show more of its relations.</span>
    </div>
  );
}
