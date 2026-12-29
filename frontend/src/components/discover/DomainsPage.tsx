// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { LayoutGrid, MoreVertical, Plus, SearchX, Sparkles } from "lucide-react";
import { useRouter, useSearchParams } from "next/navigation";
import { useCallback, useEffect, useState } from "react";
import { api } from "@/app/lib";
import { Badge, Breadcrumb, Button, EmptyState, IconButton, Menu, PageHeader, Skeleton, toast } from "@/components/shell";
import { errorMessage } from "@/components/workspace/ui";
import { AssetCard, CardGrid, CardSkeletons, DomainCard, Markdown } from "./Cards";
import { DomainTile } from "./bits";
import DomainDialog, { DeleteDomainDialog, type DomainPreset } from "./DomainDialog";
import { buildQuery, EMPTY } from "./query";
import type { Asset, Domain, SearchResult, SuggestedDomain } from "./types";

const HEAD = "mx-auto max-w-[1136px] px-6 pb-8 pt-5";

function useTags() {
  const [tags, setTags] = useState<string[]>([]);
  useEffect(() => { api<SearchResult>("/api/discover/search?limit=1").then((r) => setTags(r.facets.tags.map((t) => t.value))).catch(() => undefined); }, []);
  return tags;
}

const presetOf = (s: SuggestedDomain): DomainPreset => ({ name: s.name, subtitle: s.subtitle, description: s.description, icon: s.icon, color: s.color, keywords: s.keywords, assetCount: s.asset_count });
const domainHref = (name: string) => `/discover?q=${encodeURIComponent(buildQuery({ ...EMPTY, domain: name }))}`;

function ErrorBanner({ message, onRetry }: { message: string; onRetry: () => void }) {
  return (
    <div role="alert" className="flex items-center gap-3 rounded border border-[var(--err)] bg-[var(--err-bg)] px-3 py-2">
      <span className="min-w-0 flex-1">{message}</span><Button size="sm" onClick={onRetry}>Retry</Button>
    </div>
  );
}

/** Every domain created in Discover, as cards, with create, edit and delete. */
export function AllDomainsPage() {
  const router = useRouter();
  const tags = useTags();
  const [items, setItems] = useState<Domain[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [dialog, setDialog] = useState<{ domain?: Domain } | null>(null);
  const [deleting, setDeleting] = useState<Domain | null>(null);
  const [canCurate, setCanCurate] = useState(false);
  const load = useCallback(() => { api<{ items: Domain[]; can_curate: boolean }>("/api/discover/domains").then((d) => { setItems(d.items); setCanCurate(d.can_curate); setError(null); }).catch((e) => setError(errorMessage(e))); }, []);
  useEffect(() => { load(); }, [load]);
  return (
    <div className={HEAD}>
      <PageHeader breadcrumb={[{ label: "Discover", href: "/discover" }, { label: "Domains" }]} icon={<LayoutGrid />} iconHue="blue" title="Domains"
        description="Business areas that group related assets."
        actions={canCurate ? <Button variant="primary" icon={<Plus />} onClick={() => setDialog({})}>Create domain</Button> : undefined} />
      <div className="border-t border-[var(--divider)] pt-6">
        {error && <ErrorBanner message={error} onRetry={() => { setError(null); load(); }} />}
        {!items && !error && <CardSkeletons />}
        {items && items.length === 0 && (
          <EmptyState art="folder" title="No domains yet" description={canCurate ? "Create a domain to group related assets under a business area, or start from the suggested domains." : "A workspace admin can create domains to group related assets under a business area."}
            action={canCurate ? <div className="flex gap-2"><Button variant="primary" icon={<Plus />} onClick={() => setDialog({})}>Create domain</Button><Button href="/discover/recommended-domains" icon={<Sparkles />}>View suggested domains</Button></div> : undefined} />
        )}
        {items && items.length > 0 && (
          <CardGrid>{items.map((d) => <DomainCard key={d.id} domain={d} href={domainHref(d.name)} onEdit={canCurate ? () => setDialog({ domain: d }) : undefined} onDelete={canCurate ? () => setDeleting(d) : undefined} />)}</CardGrid>
        )}
      </div>
      {dialog && <DomainDialog domain={dialog.domain} tags={tags} onClose={() => setDialog(null)} onSaved={(d) => { setDialog(null); if (dialog.domain) load(); else router.push(domainHref(d.name)); }} />}
      {deleting && <DeleteDomainDialog domain={deleting} onClose={() => setDeleting(null)} onDeleted={() => { setDeleting(null); load(); }} />}
    </div>
  );
}

/** Suggested domains list, or the assets matching one suggestion when `?domain=<key>` is set. */
export function SuggestedDomainsPage() {
  const params = useSearchParams();
  const key = params.get("domain");
  const router = useRouter();
  const tags = useTags();
  const [canCurate, setCanCurate] = useState(false);
  useEffect(() => { api<{ can_curate: boolean }>("/api/discover/domains").then((d) => setCanCurate(d.can_curate)).catch(() => undefined); }, []);
  const [items, setItems] = useState<SuggestedDomain[] | null>(null);
  const [loadedDetail, setDetail] = useState<{ domain: SuggestedDomain; items: Asset[]; exists: boolean } | null>(null);
  const detail = loadedDetail && loadedDetail.domain.key === key ? loadedDetail : null;
  const [error, setError] = useState<string | null>(null);
  const [dialog, setDialog] = useState<DomainPreset | null>(null);
  const [version, setVersion] = useState(0);

  useEffect(() => {
    if (key) api<{ domain: SuggestedDomain; items: Asset[]; exists: boolean }>(`/api/discover/suggested-domains/${encodeURIComponent(key)}`).then((d) => { setDetail(d); setError(null); }).catch((e) => setError(errorMessage(e)));
    else api<{ items: SuggestedDomain[] }>("/api/discover/suggested-domains").then((d) => { setItems(d.items); setError(null); }).catch((e) => setError(errorMessage(e)));
  }, [key, version]);

  async function dismiss(k: string, scope: "me" | "all") {
    try { await api("/api/discover/suggested-domains/dismiss", { method: "POST", body: JSON.stringify({ key: k, scope }) }); toast.success(scope === "all" ? "Suggestion dismissed for everyone" : "Suggestion dismissed"); setVersion((v) => v + 1); return true; } catch (e) { toast.error(e); return false; }
  }
  const dlg = dialog && <DomainDialog preset={dialog} tags={tags} onClose={() => setDialog(null)} onSaved={(d) => { setDialog(null); router.push(domainHref(d.name)); }} />;

  if (key) {
    return (
      <div className={HEAD}>
        <Breadcrumb items={[{ label: "Discover", href: "/discover" }, { label: "Suggested domains", href: "/discover/recommended-domains" }, { label: detail?.domain.name ?? "Domain" }]} className="mb-3" />
        {error && <ErrorBanner message={error} onRetry={() => { setError(null); setVersion((v) => v + 1); }} />}
        {!detail && !error && <div className="flex items-center gap-3"><Skeleton className="size-10 rounded-lg" /><Skeleton className="h-6 w-48" /></div>}
        {detail && (
          <>
            <div className="flex items-center gap-3">
              <DomainTile icon={detail.domain.icon} color={detail.domain.color} size={44} />
              <h1 className="min-w-0 truncate text-[22px] font-semibold leading-7 tracking-[-0.02em]" title={detail.domain.name}>{detail.domain.name}</h1>
              <Badge tone="violet">Suggested</Badge>
              <div className="ml-auto flex shrink-0 items-center gap-2">
                <Menu align="end" items={[{ label: "Dismiss for me", onSelect: () => void dismiss(detail.domain.key, "me").then((ok) => ok && router.push("/discover/recommended-domains")) }, ...(canCurate ? [{ label: "Dismiss for all", onSelect: () => void dismiss(detail.domain.key, "all").then((ok) => ok && router.push("/discover/recommended-domains")) }] : [])]}
                  trigger={<IconButton label="Suggestion actions" icon={<MoreVertical />} />} />
                {canCurate && <Button variant="primary" disabled={detail.exists} onClick={() => setDialog(presetOf(detail.domain))}>{detail.exists ? "Already created" : "Create as domain"}</Button>}
              </div>
            </div>
            <Markdown text={detail.domain.description} className="mt-3 max-w-[760px] text-[13px] leading-5 text-[var(--muted)]" />
            <div className="mt-5 border-t border-[var(--divider)] pt-6">
              {detail.items.length === 0
                ? <EmptyState icon={<SearchX size={48} className="text-[var(--faint)]" />} title="There are no assets in this domain" description="Assets whose names, descriptions or tags match this area appear here. You can add assets after creating the domain." />
                : <><p className="mb-4 text-[var(--muted)]">{detail.items.length} {detail.items.length === 1 ? "asset matches" : "assets match"} this suggestion. They are added to the domain if you create it.</p><CardGrid>{detail.items.map((a) => <AssetCard key={a.asset_id} asset={a} />)}</CardGrid></>}
            </div>
          </>
        )}
        {dlg}
      </div>
    );
  }
  return (
    <div className={HEAD}>
      <PageHeader breadcrumb={[{ label: "Discover", href: "/discover" }, { label: "Suggested domains" }]} icon={<Sparkles />} iconHue="violet" title="Suggested domains"
        description="Common business areas you can use to group assets, with the number of indexed assets that match."
        actions={<Button href="/discover/domains" icon={<LayoutGrid />}>Your domains</Button>} />
      <div className="border-t border-[var(--divider)] pt-6">
        {error && <ErrorBanner message={error} onRetry={() => { setError(null); setVersion((v) => v + 1); }} />}
        {!items && !error && <CardSkeletons />}
        {items && items.length === 0 && <EmptyState art="folder" title="No suggestions left" description="Every suggested domain is created or dismissed." action={<Button href="/discover/domains" icon={<LayoutGrid />}>View your domains</Button>} />}
        {items && items.length > 0 && <CardGrid>{items.map((d) => <DomainCard key={d.key} suggestion={d} curator={canCurate} href={`/discover/recommended-domains?domain=${encodeURIComponent(d.key)}`} onCreate={canCurate ? () => setDialog(presetOf(d)) : undefined} onDismiss={(scope) => void dismiss(d.key, scope)} />)}</CardGrid>}
      </div>
      {dlg}
    </div>
  );
}
