// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Info } from "lucide-react";
import { useEffect, useState } from "react";
import { api } from "@/app/lib";
import { Badge, Button, Dialog, Input, Select, Skeleton, hueColor } from "@/components/shell";
import { AssetIcon, TYPE_HUE, TYPE_PLURAL, TYPE_SINGULAR, TypeTile } from "./bits";
import { CheckRow, Radio } from "./fields";
import type { Asset, Domain, Section, SearchResult, SectionSelection } from "./types";

const FILTER_TYPES = ["table", "view", "notebook", "query", "dashboard", "vyx", "job"];
const EMPTY_SEL: SectionSelection = { mode: "query", filters: {}, asset_ids: [] };

function filterParams(sel: SectionSelection, text: string): URLSearchParams {
  const f = sel.filters;
  const p = new URLSearchParams({ sort: "popular", limit: "30" });
  const q = (f.q ?? "") || text;
  if (q) p.set("q", q);
  if (f.type) p.set("type", f.type);
  if (f.domain) p.set("domain", f.domain);
  if (f.mine) p.set("mine", "true");
  if (f.certified) p.set("certified", "true");
  if (f.modified_days) p.set("modified_days", String(f.modified_days));
  if (f.tag) p.set("tag", f.tag);
  return p;
}

/** Create or edit a custom Discover section. Assets come from a saved search query or a hand-picked list. */
export default function SectionDialog({ section, domains, onClose, onSave }: { section?: Section; domains: Domain[]; onClose: () => void; onSave: (s: Section) => void }) {
  const [title, setTitle] = useState(section?.title ?? "");
  const [subtitle, setSubtitle] = useState(section?.subtitle ?? "");
  const [sel, setSel] = useState<SectionSelection>(section?.selection ?? EMPTY_SEL);
  const [text, setText] = useState("");
  const [found, setFound] = useState<{ key: string; items: Asset[] } | null>(null);
  const [picked, setPicked] = useState<Asset[]>([]);
  const f = sel.filters;
  const hasFilter = Object.values(f).some(Boolean);
  const setF = (p: Partial<SectionSelection["filters"]>) => setSel((s) => ({ ...s, filters: { ...s.filters, ...p } }));

  const searchKey = sel.mode === "query" && !hasFilter ? null : `${filterParams(sel, sel.mode === "manual" ? text : "")}`;
  const results = found && found.key === searchKey ? found.items : null;
  useEffect(() => {
    if (searchKey === null) return;
    let live = true;
    const t = setTimeout(() => {
      api<SearchResult>(`/api/discover/search?${searchKey}`).then((r) => { if (live) setFound({ key: searchKey, items: r.items.filter((a) => a.type !== "column") }); }).catch(() => { if (live) setFound({ key: searchKey, items: [] }); });
    }, 200);
    return () => { live = false; clearTimeout(t); };
  }, [searchKey]);

  useEffect(() => {
    if (!section?.selection || section.selection.mode !== "manual" || !section.selection.asset_ids.length) return;
    let live = true;
    Promise.all(section.selection.asset_ids.map((id) => api<Asset>(`/api/discover/asset?asset_id=${encodeURIComponent(id)}`).catch(() => null))).then((a) => { if (live) setPicked(a.filter((x): x is Asset => !!x)); });
    return () => { live = false; };
  }, [section]);

  const valid = title.trim() !== "" && (sel.mode === "query" ? hasFilter : picked.length > 0);
  function save() {
    onSave({ id: section?.id ?? crypto.randomUUID(), kind: "custom", key: null, title: title.trim(), subtitle: subtitle.trim(), hidden: section?.hidden ?? false, required: false,
      selection: sel.mode === "manual" ? { mode: "manual", filters: {}, asset_ids: picked.map((a) => a.asset_id) } : { mode: "query", filters: f, asset_ids: [] } });
  }
  const toggle = (a: Asset) => setPicked((p) => (p.some((x) => x.asset_id === a.asset_id) ? p.filter((x) => x.asset_id !== a.asset_id) : [...p, a]));

  return (
    <Dialog title={section ? "Edit section" : "Create section"} onClose={onClose} width={1100} className="h-[min(76vh,820px)]"
      footer={<><Button onClick={onClose}>Cancel</Button><Button variant="primary" disabled={!valid} onClick={save}>Save</Button></>}>
      <div className="flex flex-col gap-4">
        <div className="grid grid-cols-[100px_1fr] items-center gap-x-3 gap-y-3">
          <span className="font-semibold">Title</span><Input value={title} onChange={(e) => setTitle(e.target.value)} placeholder="Section title" aria-label="Title" wrapperClassName="w-full" maxLength={80} />
          <span className="font-semibold">Subtitle</span><Input value={subtitle} onChange={(e) => setSubtitle(e.target.value)} placeholder="Section subtitle" aria-label="Subtitle" wrapperClassName="w-full" maxLength={160} />
        </div>
        <div className="flex items-center gap-4" role="radiogroup" aria-label="Asset selection">
          <span className="whitespace-nowrap font-semibold">Asset selection</span>
          <Radio inline checked={sel.mode === "query"} onClick={() => setSel((s) => ({ ...s, mode: "query" }))} label={<>Search query <Info size={14} className="text-[var(--muted)]" aria-label="Assets matching the filters are shown, most used first" /></>} />
          <Radio inline checked={sel.mode === "manual"} onClick={() => setSel((s) => ({ ...s, mode: "manual" }))} label={<>Manual <Info size={14} className="text-[var(--muted)]" aria-label="Pick the assets to show" /></>} />
        </div>
        <div className="grid grid-cols-[288px_1fr] gap-6">
          <div className="flex flex-col gap-3">
            <Input value={sel.mode === "manual" ? text : f.q ?? ""} onChange={(e) => (sel.mode === "manual" ? setText(e.target.value) : setF({ q: e.target.value }))} placeholder={sel.mode === "manual" ? "Search assets" : "Add search text"} aria-label="Search text" wrapperClassName="w-full" />
            <div role="radiogroup" aria-label="Type"><div className="mb-1 font-semibold">Type</div>
              {FILTER_TYPES.map((t) => <Radio key={t} checked={f.type === t} onClick={() => setF({ type: f.type === t ? undefined : t })} icon={<span style={{ color: hueColor(TYPE_HUE[t]) }} className="inline-flex"><AssetIcon type={t} /></span>} label={TYPE_PLURAL[t]} />)}</div>
            <div><div className="mb-1 font-semibold">Domains</div>
              <Select value={f.domain ?? ""} onChange={(v) => setF({ domain: v || undefined })} aria-label="Domain" className="w-full" placeholder={`Search ${domains.length} Domains`} options={[{ value: "", label: "Any domain" }, ...domains.map((d) => ({ value: d.id, label: d.name }))]} /></div>
            <div><div className="mb-1 font-semibold">Owner</div>
              <CheckRow checked={!!f.mine} onChange={(v) => setF({ mine: v || undefined })} label="Me" /></div>
            <div><div className="mb-1 font-semibold">Status</div>
              <CheckRow checked={!!f.certified} onChange={(v) => setF({ certified: v || undefined })} label="Certified" /></div>
            <div role="radiogroup" aria-label="Last Modified"><div className="mb-1 font-semibold">Last Modified</div>
              {[[1, "Within 24 hours"], [7, "Within 7 days"], [30, "Within 30 days"]].map(([d, l]) => <Radio key={d} checked={f.modified_days === d} onClick={() => setF({ modified_days: f.modified_days === d ? undefined : (d as number) })} label={l as string} />)}</div>
          </div>
          <div className="min-w-0">
            {sel.mode === "query" && !hasFilter && <div className="flex items-center gap-2 rounded-lg border border-dashed border-[var(--control-border)] bg-[var(--surface-1)] px-4 py-3 text-[var(--muted)]"><Info size={16} />Select a filter to begin creating your section</div>}
            {(sel.mode === "manual" || hasFilter) && (
              <>
                <h4 className="mb-2 font-semibold">{sel.mode === "manual" ? "Search results" : `Matching assets${results ? ` (${results.length}${results.length === 30 ? "+" : ""})` : ""}`}</h4>
                {results === null && <div role="status" aria-label="Loading" className="flex flex-col gap-2"><Skeleton className="h-8 w-full" /><Skeleton className="h-8 w-full" /><Skeleton className="h-8 w-full" /></div>}
                {results && results.length === 0 && <p className="text-[var(--muted)]">No assets match.</p>}
                <ul>{results?.map((a) => (
                  <li key={a.asset_id} className="flex h-10 items-center gap-3 border-b border-[var(--divider)] px-1">
                    {sel.mode === "manual" && <input type="checkbox" className="size-4 cursor-pointer accent-[var(--accent)]" aria-label={`Select ${a.name}`} checked={picked.some((p) => p.asset_id === a.asset_id)} onChange={() => toggle(a)} />}
                    <TypeTile type={a.type} size="sm" />
                    <span className="min-w-0 flex-1 truncate">{a.name}</span><Badge className="max-w-[240px]"><span className="truncate">{a.schema ?? TYPE_SINGULAR[a.type]}</span></Badge>
                  </li>))}</ul>
                {sel.mode === "manual" && (
                  <div className="mt-4"><h4 className="mb-2 font-semibold">Selected assets ({picked.length})</h4>
                    {picked.length === 0 ? <p className="text-[var(--muted)]">Select assets from search results above to display in this section</p>
                      : <ul>{picked.map((a) => <li key={a.asset_id} className="flex h-8 items-center gap-2"><AssetIcon type={a.type} className="text-[var(--muted)]" /><span className="flex-1 truncate">{a.name}</span><Button variant="link" onClick={() => toggle(a)}>Remove</Button></li>)}</ul>}
                  </div>
                )}
              </>
            )}
          </div>
        </div>
      </div>
    </Dialog>
  );
}
