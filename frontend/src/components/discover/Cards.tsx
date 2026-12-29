// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { ChevronDown, ChevronRight, Clock, Database, MoreVertical, X } from "lucide-react";
import Link from "next/link";
import ReactMarkdown from "react-markdown";
import { api } from "@/app/lib";
import { Badge, Button, IconButton, IconTile, Menu, Skeleton, cx, hueColor, type Hue } from "@/components/shell";
import { CertifiedMark, DOMAIN_ICONS, TYPE_HUE, locationOf, DomainTile, TYPE_SINGULAR, TypeTile, domainInk, fmtDay } from "./bits";
import type { Asset, Domain, SuggestedDomain } from "./types";

const CARD = "relative overflow-hidden rounded-xl border border-[var(--line)] bg-[var(--panel)] shadow-[var(--shadow-card)] transition-[transform,border-color,box-shadow,background-color] duration-150 hover:-translate-y-px hover:border-[var(--line-strong)] hover:bg-[var(--raised)]";

/** Hairline across the top of a card in the card's accent, so cards read as colored without a loud fill. */
function Edge({ color }: { color: string }) {
  return <span aria-hidden className="pointer-events-none absolute inset-x-0 top-0 h-px opacity-80" style={{ background: `linear-gradient(90deg, transparent, ${color}, transparent)` }} />;
}

/** `plainLinks` renders links as text, for markdown placed inside a link (a card), where a nested anchor is invalid. */
export function Markdown({ text, className, plainLinks }: { text: string; className?: string; plainLinks?: boolean }) {
  return (
    <div className={className}>
      <ReactMarkdown allowedElements={["p", "strong", "em", "code", "li", "ul", "ol", "a"]} unwrapDisallowed
        components={{
          p: ({ children }) => <p>{children}</p>,
          strong: ({ children }) => <strong className="font-semibold text-[var(--text)]">{children}</strong>,
          a: ({ href, children }) => plainLinks ? <span className="text-[var(--link)]">{children}</span>
            : <a href={href} target="_blank" rel="noopener noreferrer" className="text-[var(--link)] hover:underline">{children}</a>,
          code: ({ children }) => <code className="rounded bg-[var(--tag-bg)] px-1 font-mono text-[12px]">{children}</code>,
        }}>
        {text}
      </ReactMarkdown>
    </div>
  );
}

/** Section title on a tinted icon tile with a collapse chevron, subtitle and "View all". */
export function SectionHeader({ title, subtitle, icon, hue = "blue", collapsed, onToggle, onViewAll, children }: {
  title: string; subtitle?: React.ReactNode; icon?: React.ReactNode; hue?: Hue; collapsed?: boolean; onToggle?: () => void; onViewAll?: () => void; children?: React.ReactNode;
}) {
  const heading = (
    <>
      {icon && <IconTile icon={icon} hue={hue} size="md" />}
      <span className="min-w-0">
        <span className="block truncate text-[16px] font-semibold leading-6 tracking-[-0.01em]">{title}</span>
        {subtitle && <span className="block truncate text-[13px] font-normal leading-[18px] text-[var(--muted)]">{subtitle}</span>}
      </span>
    </>
  );
  return (
    <div className="flex items-center justify-between gap-4 pb-4">
      <h3 className="min-w-0">
        {onToggle ? (
          <button type="button" onClick={onToggle} aria-expanded={!collapsed} className="group flex max-w-full cursor-pointer items-center gap-3 text-left">
            {heading}
            <ChevronDown size={16} className={cx("shrink-0 text-[var(--muted)] transition-transform group-hover:text-[var(--text)]", !collapsed && "rotate-180")} />
          </button>
        ) : <span className="flex items-center gap-3">{heading}</span>}
      </h3>
      <div className="flex shrink-0 items-center gap-2">
        {children}
        {onViewAll && <button type="button" onClick={onViewAll} className="inline-flex h-6 cursor-pointer items-center gap-0.5 rounded px-1 text-[13px] text-[var(--link)] hover:underline">View all<ChevronRight size={14} /></button>}
      </div>
    </div>
  );
}

export function CardGrid({ children }: { children: React.ReactNode }) {
  return <div className="grid grid-cols-[repeat(auto-fill,minmax(240px,1fr))] gap-4">{children}</div>;
}

/** Placeholder cards while a grid of domains or assets loads. */
export function CardSkeletons({ count = 4, height = 176 }: { count?: number; height?: number }) {
  return (
    <div role="status" aria-label="Loading" className="grid grid-cols-[repeat(auto-fill,minmax(240px,1fr))] gap-4">
      {Array.from({ length: count }, (_, i) => (
        <div key={i} style={{ height }} className="flex flex-col gap-3 rounded-xl border border-[var(--line)] bg-[var(--panel)] p-4">
          <div className="flex items-center gap-3"><Skeleton className="size-10 rounded-lg" /><Skeleton className="h-4 w-1/2" /></div>
          <Skeleton className="h-3 w-full" /><Skeleton className="h-3 w-4/5" /><Skeleton className="mt-auto h-5 w-16" />
        </div>
      ))}
    </div>
  );
}

/** Asset card for the Discover sections: tile, name and type, description, last updated and location. */
export function AssetCard({ asset }: { asset: Asset }) {
  const openIt = () => { void api("/api/discover/open", { method: "POST", body: JSON.stringify({ asset_id: asset.asset_id }), quiet: true }).catch(() => undefined); };
  return (
    <Link href={asset.href} onClick={openIt} className={cx(CARD, "flex h-[216px] min-w-0 flex-col gap-2.5 p-4")}>
      <Edge color={hueColor(TYPE_HUE[asset.type] ?? "blue")} />
      <div className="flex items-center gap-3">
        <TypeTile type={asset.type} size="lg" />
        <div className="min-w-0 flex-1">
          <div className="flex items-center gap-1 text-[13px] font-semibold leading-5"><span className="truncate">{asset.name}</span>{asset.certification && <CertifiedMark />}</div>
          <div className="truncate text-[12px] leading-4 text-[var(--muted)]">{TYPE_SINGULAR[asset.type] ?? asset.type}</div>
        </div>
      </div>
      {asset.description
        ? <Markdown text={asset.description} plainLinks className="line-clamp-3 text-[12px] leading-4 text-[var(--muted)]" />
        : <p className="text-[12px] leading-4 text-[var(--muted)]">{asset.reason ?? "No description yet."}</p>}
      <div className="mt-auto flex min-w-0 flex-col gap-1 text-[12px] leading-4 text-[var(--muted)]">
        {asset.updated_at != null && <span className="flex items-center gap-1.5 truncate"><Clock size={12} className="shrink-0" />Updated {fmtDay(asset.updated_at)}</span>}
        <span className="flex items-center gap-1.5 truncate"><Database size={12} className="shrink-0" /><span className="truncate">{locationOf(asset)}</span></span>
      </div>
    </Link>
  );
}

/** Domain card. A real domain links to its assets; a suggestion offers Create and a dismiss menu. */
export function DomainCard({ domain, suggestion, onCreate, onDismiss, href, onEdit, onDelete, curator }: {
  domain?: Domain; suggestion?: SuggestedDomain; onCreate?: () => void; onDismiss?: (scope: "me" | "all") => void; href: string;
  onEdit?: () => void; onDelete?: () => void; curator?: boolean; /** Dismissing for everyone is a curator's right. */
}) {
  const d = domain ?? suggestion!;
  const menu = onDismiss
    ? [{ label: "Dismiss for me", onSelect: () => onDismiss("me") }, ...(curator ? [{ label: "Dismiss for all", onSelect: () => onDismiss("all") }] : [])]
    : onEdit && onDelete ? [{ label: "Edit domain", onSelect: onEdit }, { type: "separator" as const }, { label: "Delete domain", danger: true, onSelect: onDelete }] : null;
  return (
    <div className="group relative">
      <Link href={href} className={cx(CARD, "flex h-[176px] flex-col gap-2.5 p-4")}>
        <Edge color={d.color} />
        <div className="flex items-center gap-3">
          <DomainTile icon={d.icon} color={d.color} />
          <h4 className="min-w-0 flex-1 break-words pr-8 text-[14px] font-semibold leading-5 line-clamp-2" title={d.name}>{d.name}</h4>
        </div>
        {d.subtitle
          ? <p className="line-clamp-2 shrink-0 text-[13px] leading-[18px] text-[var(--muted)]">{d.subtitle}</p>
          : <Markdown text={d.description} plainLinks className="line-clamp-2 shrink-0 text-[13px] leading-[18px] text-[var(--muted)]" />}
        <div className="mt-auto"><Badge>{d.asset_count} {d.asset_count === 1 ? "asset" : "assets"}</Badge></div>
      </Link>
      {onCreate && <Button size="sm" variant="primary" className="absolute bottom-4 right-4" onClick={onCreate}>Create</Button>}
      {menu && (
        <div className="absolute right-3 top-3 opacity-0 transition-opacity focus-within:opacity-100 group-hover:opacity-100">
          <Menu align="end" items={menu} trigger={<IconButton label={`Actions for ${d.name}`} icon={<MoreVertical />} tooltip={false} />} />
        </div>
      )}
    </div>
  );
}

/** Promotional banner shown until the first domain exists or the banner is dismissed. */
export function DomainBanner({ suggestions, onView, onCreate, onDismiss }: { suggestions: SuggestedDomain[]; onView: () => void; onCreate?: () => void; onDismiss: () => void }) {
  return (
    <section className="relative mb-12 mt-2 flex flex-col gap-6 overflow-hidden rounded-2xl border border-[var(--accent-line)] px-6 py-8 lg:flex-row" aria-label="Domains"
      style={{ background: "linear-gradient(135deg, color-mix(in srgb, var(--accent-2) 20%, var(--bg)) 0%, color-mix(in srgb, var(--accent) 16%, var(--bg)) 55%, color-mix(in srgb, var(--accent-3) 12%, var(--bg)) 100%)" }}>
      <span aria-hidden className="pointer-events-none absolute -right-20 -top-24 size-72 rounded-full opacity-60 blur-3xl" style={{ background: "var(--accent-2-bg)" }} />
      <div className="absolute right-2 top-2 z-10"><IconButton label="Dismiss banner" size="sm" icon={<X />} tooltip={false} onClick={onDismiss} /></div>
      <div className="relative z-10 flex shrink-0 flex-col justify-center gap-2 lg:w-[380px]">
        <h2 className="ls-gradient-text w-fit text-[22px] font-semibold leading-7 tracking-[-0.02em]">Supercharge discovery with Domains</h2>
        <p className="mt-1 text-[13px] leading-5 text-[var(--text)]">Group related tables, notebooks, dashboards and jobs into business domains so people can find the data that relates to their needs.</p>
        <div className="mt-3 flex flex-wrap gap-2">
          <Button variant="primary" onClick={onView}>View suggested domains</Button>
          {onCreate && <Button onClick={onCreate}>Create a domain</Button>}
        </div>
      </div>
      <div className="relative z-10 grid min-w-0 flex-1 grid-cols-[repeat(auto-fill,minmax(200px,1fr))] gap-3">
        {suggestions.slice(0, 4).map((s) => (
          <div key={s.key} className="ls-glass flex min-h-[96px] flex-col gap-1 rounded-xl border border-[var(--line)] p-3.5">
            <div className="flex items-center gap-2 text-[13px] font-semibold leading-5"><span style={{ color: domainInk(s.color) }} className="inline-flex"><DomainGlyph icon={s.icon} /></span>{s.name}</div>
            <span className="line-clamp-2 text-[12px] leading-4 text-[var(--muted)]">{s.subtitle}</span>
            <span className="mt-auto text-[12px] leading-4 text-[var(--muted)]">{s.asset_count} {s.asset_count === 1 ? "asset" : "assets"}</span>
          </div>
        ))}
      </div>
    </section>
  );
}

function DomainGlyph({ icon }: { icon: string }) {
  const I = DOMAIN_ICONS[icon];
  return I ? <I size={16} aria-hidden /> : null;
}
