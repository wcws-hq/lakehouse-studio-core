// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { BadgeCheck, Flame, LayoutGrid, Lightbulb, Sparkles, TrendingUp, Layers } from "lucide-react";
import { useRouter } from "next/navigation";
import { useState, type ReactNode } from "react";
import { Button, EmptyState, type Hue } from "@/components/shell";
import { AssetCard, CardGrid, DomainCard, SectionHeader } from "./Cards";
import { buildQuery, EMPTY } from "./query";
import type { Asset, Domain, HomeData, Section, SuggestedDomain } from "./types";

const SECTION_LOOK: Record<string, { icon: ReactNode; hue: Hue }> = {
  browse_by_domain: { icon: <LayoutGrid />, hue: "blue" }, suggested_domains: { icon: <Sparkles />, hue: "violet" }, certified: { icon: <BadgeCheck />, hue: "emerald" },
  popular: { icon: <Flame />, hue: "amber" }, trending: { icon: <TrendingUp />, hue: "rose" }, suggested_assets: { icon: <Lightbulb />, hue: "cyan" },
};
const CUSTOM_LOOK = { icon: <Layers />, hue: "blue" } as const;

/** Cards for one section, or null when the section has nothing to show. */
export function sectionData(s: Section, home: HomeData): { domains?: Domain[]; suggestions?: SuggestedDomain[]; assets?: Asset[] } | null {
  let out: { domains?: Domain[]; suggestions?: SuggestedDomain[]; assets?: Asset[] };
  switch (s.key) {
    case "browse_by_domain": out = { domains: home.domains }; break;
    case "suggested_domains": out = { suggestions: home.suggested_domains }; break;
    case "certified": out = { assets: home.certified }; break;
    case "popular": out = { assets: home.popular }; break;
    case "trending": out = { assets: home.trending }; break;
    case "suggested_assets": out = { assets: home.recommended }; break;
    default: out = { assets: home.custom[s.id] ?? [] };
  }
  const n = (out.domains ?? out.suggestions ?? out.assets ?? []).length;
  return n ? out : null;
}

export function SectionBody({ section, data, home, hideViewAll, curator, onCreateDomain, onDismiss, onEditDomain, onDeleteDomain }: {
  section: Section; data: NonNullable<ReturnType<typeof sectionData>>; home: HomeData; hideViewAll?: boolean; curator?: boolean;
  onCreateDomain: (s: SuggestedDomain) => void; onDismiss: (key: string, scope: "me" | "all") => void;
  onEditDomain: (d: Domain) => void; onDeleteDomain: (d: Domain) => void;
}) {
  const router = useRouter();
  const [collapsed, setCollapsed] = useState(false);
  const viewAll = (): (() => void) | undefined => {
    switch (section.key) {
      case "browse_by_domain": return data.domains && data.domains.length > 8 ? () => router.push("/discover/domains") : undefined;
      case "suggested_domains": return () => router.push("/discover/recommended-domains");
      case "certified": return () => router.push(`/discover?q=${encodeURIComponent("certified:true")}`);
      case "popular": case "trending": return () => router.push("/discover?all=1&sort=popular");
      case "suggested_assets": return () => router.push("/discover?all=1");
      default: {
        const sel = section.selection;
        if (!sel || sel.mode === "manual") return undefined;
        const f = sel.filters;
        const q = buildQuery({ ...EMPTY, text: f.q ?? "", type: f.type ?? "", domain: home.domains.find((d) => d.id === f.domain)?.name ?? "", owner: f.mine ? "me" : "", certified: !!f.certified, tag: f.tag ?? "", modified: f.modified_days ?? 0 });
        return () => router.push(`/discover?q=${encodeURIComponent(q)}`);
      }
    }
  };
  return (
    <section aria-label={section.title}>
      <SectionHeader title={section.title} subtitle={section.subtitle} {...(SECTION_LOOK[section.key ?? ""] ?? CUSTOM_LOOK)} collapsed={collapsed} onToggle={() => setCollapsed((c) => !c)} onViewAll={hideViewAll ? undefined : viewAll()} />
      {!collapsed && (
        <CardGrid>
          {data.domains?.slice(0, 8).map((d) => <DomainCard key={d.id} domain={d} href={`/discover?q=${encodeURIComponent(buildQuery({ ...EMPTY, domain: d.name }))}`} onEdit={curator ? () => onEditDomain(d) : undefined} onDelete={curator ? () => onDeleteDomain(d) : undefined} />)}
          {data.suggestions?.slice(0, 8).map((d) => <DomainCard key={d.key} suggestion={d} href={`/discover/recommended-domains?domain=${d.key}`} onCreate={curator ? () => onCreateDomain(d) : undefined} curator={curator} onDismiss={(scope) => onDismiss(d.key, scope)} />)}
          {data.assets?.slice(0, 8).map((a) => <AssetCard key={a.asset_id} asset={a} />)}
        </CardGrid>
      )}
    </section>
  );
}

export function NothingYet({ onCreate }: { onCreate?: () => void }) {
  return <EmptyState art="search" title="Nothing to show yet" description="Discover fills up as tables, notebooks, dashboards and jobs are created and used. Create a domain to start organizing them." action={onCreate && <Button variant="primary" onClick={onCreate}>Create a domain</Button>} />;
}
