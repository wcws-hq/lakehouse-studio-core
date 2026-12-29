// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { useCallback, useEffect, useMemo, useState, useSyncExternalStore } from "react";
import { Compass, Pencil, Plus } from "lucide-react";
import { api } from "@/app/lib";
import { Button, PageHeader, toast } from "@/components/shell";
import { FeedbackLink } from "@/components/ml/FeedbackLink";
import { errorMessage } from "@/components/workspace/ui";
import { CardSkeletons, DomainBanner } from "./Cards";
import DomainDialog, { DeleteDomainDialog, type DomainPreset } from "./DomainDialog";
import DomainHeader from "./DomainHeader";
import EditSections from "./EditSections";
import FilterRail from "./FilterRail";
import GlossaryMatches from "@/components/graph/GlossaryMatches";
import PreviewPanel from "./PreviewPanel";
import ResultsView from "./ResultsView";
import SearchHeader from "./SearchHeader";
import { NothingYet, SectionBody, sectionData } from "./Sections";
import { activeFilterCount, buildQuery, EMPTY, parseQuery } from "./query";
import type { Domain, Facets, HomeData, Layout, SearchResult, SuggestedDomain } from "./types";

const BANNER_KEY = "ls-discover-banner-dismissed";
const BANNER_EVENT = "ls-discover-banner";
const subscribeBanner = (cb: () => void) => { window.addEventListener(BANNER_EVENT, cb); return () => window.removeEventListener(BANNER_EVENT, cb); };

export default function DiscoverPage() {
  const router = useRouter();
  const pathname = usePathname();
  const sp = useSearchParams();
  const q = sp.get("q") ?? "";
  const all = sp.get("all") === "1";
  const sort = sp.get("sort") ?? "relevance";
  const view = sp.get("view") === "list" ? "list" : "detail";
  const results = q.trim() !== "" || all;
  const parsed = useMemo(() => parseQuery(q), [q]);

  const [home, setHome] = useState<HomeData | null>(null);
  const [domains, setDomains] = useState<Domain[]>([]);
  const [canCurate, setCanCurate] = useState(false); // workspace admins and data stewards curate domains and the page layout
  const [facets, setFacets] = useState<Facets | null>(null);
  const [allTags, setAllTags] = useState<string[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [version, setVersion] = useState(0);
  const [railOpen, setRailOpen] = useState(false);
  const [sel, setSel] = useState<{ key: string; id: string } | null>(null);
  const selKey = `${q}|${all}`;
  const selected = sel && sel.key === selKey ? sel.id : null;
  const setSelected = (id: string | null) => setSel(id ? { key: selKey, id } : null);
  const bannerGone = useSyncExternalStore(subscribeBanner, () => localStorage.getItem(BANNER_KEY) === "1", () => true);
  const [editing, setEditing] = useState<{ layout: Layout; hasDraft: boolean } | null>(null);
  const [domainDialog, setDomainDialog] = useState<{ domain?: Domain; preset?: DomainPreset } | null>(null);
  const [deleting, setDeleting] = useState<Domain | null>(null);
  const refresh = useCallback(() => setVersion((v) => v + 1), []);

  useEffect(() => { api<{ items: Domain[]; can_curate: boolean }>("/api/discover/domains").then((d) => { setDomains(d.items); setCanCurate(d.can_curate); }).catch((e) => setError(errorMessage(e))); }, [version]);
  useEffect(() => {
    if (results) return;
    api<HomeData>("/api/discover/home").then((h) => { setHome(h); setError(null); }).catch((e) => setError(errorMessage(e)));
  }, [results, version]);
  useEffect(() => { api<SearchResult>("/api/discover/search?limit=1").then((r) => { setAllTags(r.facets.tags.map((t) => t.value)); setFacets((f) => f ?? r.facets); }).catch(() => undefined); }, [version]);

  /** Updates the URL. A new search or filter is a history entry so Back returns to the previous results; sort and layout replace the entry. */
  const go = useCallback((patch: Record<string, string | null>, replace = false) => {
    const next = new URLSearchParams(sp.toString());
    for (const [k, v] of Object.entries(patch)) { if (v == null || v === "") next.delete(k); else next.set(k, v); }
    const s = next.toString();
    const url = s ? `${pathname}?${s}` : pathname;
    if (replace) router.replace(url); else router.push(url);
  }, [sp, router, pathname]);
  const onQuery = (nq: string) => go({ q: nq || null, all: null });

  async function startEdit() {
    try {
      const l = await api<{ published: Layout; draft: Layout | null }>("/api/discover/layout");
      setEditing({ layout: l.draft ?? l.published, hasDraft: !!l.draft });
    } catch (e) { toast.error(e); }
  }
  async function dismiss(key: string, scope: "me" | "all") {
    try { await api("/api/discover/suggested-domains/dismiss", { method: "POST", body: JSON.stringify({ key, scope }) }); toast.success(scope === "all" ? "Suggestion dismissed for everyone" : "Suggestion dismissed"); refresh(); } catch (e) { toast.error(e); }
  }
  const presetOf = (s: SuggestedDomain): DomainPreset => ({ name: s.name, subtitle: s.subtitle, description: s.description, icon: s.icon, color: s.color, keywords: s.keywords, assetCount: s.asset_count });
  const activeDomain = parsed.domain ? domains.find((d) => d.name.toLowerCase() === parsed.domain.toLowerCase()) : undefined;

  if (editing && home) {
    return <EditSections initial={editing.layout} hasDraft={editing.hasDraft} home={home} domains={domains} onExit={() => setEditing(null)} onSaved={() => { setEditing(null); refresh(); }} />;
  }

  const titleRow = (
    <PageHeader className="mb-4 mt-5" icon={<Compass />} iconHue="amber" title="Discover" description="Find, understand and organize the tables, notebooks, dashboards and jobs in this workspace."
      actions={<>
        <FeedbackLink area="Discover" />
        {canCurate && <Button icon={<Pencil />} onClick={() => void startEdit()}>Edit sections</Button>}
        {canCurate && <Button variant="primary" icon={<Plus />} onClick={() => setDomainDialog({})}>Create domain</Button>}
      </>} />
  );

  const visible = home?.layout.sections.filter((s) => !s.hidden).map((s) => ({ s, data: sectionData(s, home) })).filter((x) => x.data) ?? [];
  const showBanner = !!home && !bannerGone && domains.length === 0 && home.suggested_domains.length > 0;

  return (
    <div className="flex h-full min-h-0 flex-col">
      {results ? <h1 className="sr-only">Discover</h1> : <div className="shrink-0 px-6"><div className="mx-auto max-w-[1136px]">{titleRow}</div></div>}
      <SearchHeader q={q} parsed={parsed} domains={domains} results={results} railOpen={railOpen} activeCount={activeFilterCount(parsed)} onToggleRail={() => setRailOpen((o) => !o)} onQuery={onQuery} />
      <div className="min-h-0 flex-1 overflow-auto px-6">
        <div className="mx-auto flex max-w-[1136px] items-start gap-0 pb-8 pt-5">
          {railOpen && <FilterRail parsed={parsed} facets={facets} domains={domains} onQuery={onQuery} />}
          {results ? (
            <>
              <ResultsView parsed={parsed} domains={domains} sort={sort} view={view} selectedId={selected} version={version}
                onSort={(s) => go({ sort: s === "relevance" ? null : s }, true)} onView={(v) => go({ view: v === "list" ? "list" : null }, true)} onSelect={setSelected} onFacets={(r) => setFacets(r.facets)}
                header={<>
                  <GlossaryMatches q={parsed.text} />
                  {activeDomain && <DomainHeader domain={activeDomain} onEdit={canCurate ? () => setDomainDialog({ domain: activeDomain }) : undefined} onDelete={canCurate ? () => setDeleting(activeDomain) : undefined} />}
                </>} />
              {selected && <div className="ml-4 self-stretch"><PreviewPanel key={selected} assetId={selected} domains={domains} tagKeys={[...new Set(allTags.map((t) => t.split(": ")[0]))]} version={version} onClose={() => setSelected(null)} onChanged={refresh} /></div>}
            </>
          ) : (
            <div className="min-w-0 flex-1">
              {error && <div role="alert" className="mb-4 flex items-center gap-3 rounded border border-[var(--err)] bg-[var(--err-bg)] px-3 py-2"><span className="min-w-0 flex-1">{error}</span><Button size="sm" onClick={() => { setError(null); refresh(); }}>Retry</Button></div>}
              {!home && !error && <div className="flex flex-col gap-10"><CardSkeletons count={4} /><CardSkeletons count={4} height={216} /></div>}
              {showBanner && home && <DomainBanner suggestions={home.suggested_domains} onView={() => router.push("/discover/recommended-domains")} onCreate={canCurate ? () => setDomainDialog({}) : undefined} onDismiss={() => { localStorage.setItem(BANNER_KEY, "1"); window.dispatchEvent(new Event(BANNER_EVENT)); }} />}
              {home && visible.length === 0 && <NothingYet onCreate={canCurate ? () => setDomainDialog({}) : undefined} />}
              <div className="flex flex-col gap-10">
                {home && visible.map(({ s, data }) => (
                  <SectionBody key={s.id} section={s} data={data!} home={home} curator={canCurate} onCreateDomain={(d) => setDomainDialog({ preset: presetOf(d) })} onDismiss={(k, scope) => void dismiss(k, scope)}
                    onEditDomain={(d) => setDomainDialog({ domain: d })} onDeleteDomain={setDeleting} />
                ))}
              </div>
            </div>
          )}
        </div>
      </div>
      {domainDialog && <DomainDialog domain={domainDialog.domain} preset={domainDialog.preset} tags={allTags} onClose={() => setDomainDialog(null)}
        onSaved={(d) => {
          const old = domainDialog.domain;
          setDomainDialog(null);
          refresh();
          if (!old) router.push(`/discover?q=${encodeURIComponent(buildQuery({ ...EMPTY, domain: d.name }))}`);
          else if (activeDomain?.id === old.id && d.name !== old.name) go({ q: buildQuery({ ...parsed, domain: d.name }) }, true);
        }} />}
      {deleting && <DeleteDomainDialog domain={deleting} onClose={() => setDeleting(null)}
        onDeleted={(d) => { setDeleting(null); if (parsed.domain.toLowerCase() === d.name.toLowerCase()) go({ q: null }, true); refresh(); }} />}
    </div>
  );
}
