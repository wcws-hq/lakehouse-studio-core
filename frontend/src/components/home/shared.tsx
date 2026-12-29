// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { Database, FileTerminal, FolderArchive, LayoutDashboard, LibraryBig, NotebookText, Sigma, Star, Table2, TableProperties, type LucideIcon } from "lucide-react";
import { api } from "@/app/lib";
import { Badge, IconTile, Skeleton, cx, type BadgeTone, type Hue } from "@/components/shell";

export type Kind = "notebook" | "query" | "dashboard" | "catalog" | "schema" | "table" | "view" | "volume" | "function";
export type Item = {
  id: string; kind: Kind; type: string; name: string; subtitle: string; href: string; starred: boolean;
  fqn?: string; updated_at: number | null; opened_at: number | null; open_count: number;
};

const KIND_ICON: Record<Kind, LucideIcon> = {
  notebook: NotebookText, query: FileTerminal, dashboard: LayoutDashboard, catalog: LibraryBig, schema: Database, table: Table2, view: TableProperties,
  volume: FolderArchive, function: Sigma,
};
const KIND_HUE: Record<Kind, Hue> = {
  notebook: "blue", query: "violet", dashboard: "cyan", catalog: "amber", schema: "amber", table: "emerald", view: "emerald", volume: "rose", function: "violet",
};
const KIND_TONE: Record<Kind, BadgeTone | "violet" | "cyan"> = {
  notebook: "info", query: "violet", dashboard: "cyan", catalog: "warn", schema: "warn", table: "ok", view: "ok", volume: "neutral", function: "violet",
};

/** Relative time with second precision: "8 seconds ago", "1 minute ago", "3 months ago". */
export function relTime(ms: number): string {
  const s = Math.max(0, Math.round((Date.now() - ms) / 1000));
  const units: [number, string][] = [[365 * 86400, "year"], [30 * 86400, "month"], [86400, "day"], [3600, "hour"], [60, "minute"], [1, "second"]];
  const [size, label] = units.find(([d]) => s >= d) ?? units[units.length - 1];
  const n = Math.floor(s / size);
  return `${n} ${label}${n === 1 ? "" : "s"} ago`;
}

/** Persists the favorite flag through the endpoint that owns the item. */
export async function setStarred(item: Item, starred: boolean): Promise<void> {
  if (item.fqn) {
    if (starred) await api("/api/catalog/favorites", { method: "PUT", body: JSON.stringify({ fqn: item.fqn }) });
    else await api(`/api/catalog/favorites?fqn=${encodeURIComponent(item.fqn ?? "")}`, { method: "DELETE" });
  } else if (item.kind === "dashboard") {
    await api(`/api/dashboards/${item.id}`, { method: "PATCH", body: JSON.stringify({ starred }) });
  } else {
    await api(`/api/workspace/nodes/${item.id}`, { method: "PATCH", body: JSON.stringify({ starred }) });
  }
}

const GRID = "grid items-center gap-3 px-3";

type Columns = { when: string; type: string; actions?: boolean };
const template = ({ actions }: Columns) => (actions ? "minmax(0,1fr) 190px 116px 36px" : "minmax(0,1fr) 190px 116px");

/** Card around a list of ResourceRows, with an optional column header line. */
export function ResourceList({ columns, children, ariaBusy }: { columns?: Columns; children: React.ReactNode; ariaBusy?: boolean }) {
  return (
    <div className="overflow-hidden rounded-lg border border-[var(--line)] bg-[var(--surface-1)] shadow-[var(--shadow-card)]" aria-busy={ariaBusy || undefined}>
      {columns && (
        <div className={cx(GRID, "h-9 border-b border-[var(--line)] bg-[var(--raised)] text-[12px] font-semibold tracking-wide text-[var(--muted)] max-md:hidden")} style={{ gridTemplateColumns: template(columns) }}>
          <span>Name</span><span>{columns.when}</span><span>{columns.type}</span>{columns.actions && <span />}
        </div>
      )}
      <ol>{children}</ol>
    </div>
  );
}

/**
 * One list row shared by Home and Recents: hue-coded icon tile, name with muted path, time column, tinted type badge and an optional favorite toggle.
 */
export function ResourceRow({ item, when, columns, onToggleStar }: { item: Item; when: string; columns: Columns; onToggleStar?: (item: Item) => void }) {
  const Ico = KIND_ICON[item.kind];
  return (
    <li className="group/row relative border-b border-[var(--divider)] last:border-b-0">
      <Link href={item.href} className={cx(GRID, "min-h-[56px] py-2 text-[13px] leading-5 text-[var(--text)] outline-none transition-colors hover:bg-[var(--hover)] focus-visible:bg-[var(--hover)] focus-visible:shadow-[inset_0_0_0_2px_var(--focus)]")}
        style={{ gridTemplateColumns: template(columns) }}>
        <span className="flex min-w-0 items-center gap-3">
          <IconTile icon={<Ico />} hue={KIND_HUE[item.kind]} size="md" />
          <span className="min-w-0">
            <span className="block truncate font-semibold">{item.name}</span>
            <span className="block truncate text-[12px] text-[var(--muted)]">{item.subtitle}</span>
          </span>
        </span>
        <span className="truncate text-[var(--muted)] max-md:hidden">{when}</span>
        <span className="max-md:hidden"><Badge tone={KIND_TONE[item.kind]}>{item.type}</Badge></span>
        {columns.actions && <span />}
      </Link>
      {onToggleStar && (
        <button type="button" onClick={() => onToggleStar(item)} title={item.starred ? "Remove from favorites" : "Add to favorites"} aria-label={item.starred ? `Remove ${item.name} from favorites` : `Add ${item.name} to favorites`}
          aria-pressed={item.starred}
          className={cx("absolute right-2 top-1/2 flex size-7 -translate-y-1/2 cursor-pointer items-center justify-center rounded-md text-[var(--muted)] transition-opacity hover:bg-[var(--hover)] hover:text-[var(--text)] focus-visible:opacity-100 group-hover/row:opacity-100", item.starred ? "opacity-100" : "opacity-0")}>
          <Star size={16} strokeWidth={1.75} className={item.starred ? "fill-[var(--warn)] text-[var(--warn)]" : ""} />
        </button>
      )}
    </li>
  );
}

/** Loading placeholder with the same geometry as ResourceRow. */
export function SkeletonRows({ count, columns, label = "Loading" }: { count: number; columns?: Columns; label?: string }) {
  const rows = Array.from({ length: count }, (_, i) => (
    <li key={i} className="border-b border-[var(--divider)] last:border-b-0">
      <div className={cx(GRID, "min-h-[56px] py-2")} style={{ gridTemplateColumns: template(columns ?? { when: "", type: "" }) }}>
        <span className="flex min-w-0 items-center gap-3">
          <Skeleton className="size-8 shrink-0 rounded-lg" />
          <span className="flex min-w-0 flex-1 flex-col gap-2">
            <Skeleton className="h-3" style={{ width: `${[46, 38, 52, 34, 44][i % 5]}%` }} />
            <Skeleton className="h-2.5" style={{ width: `${[62, 56, 70, 48, 58][i % 5]}%` }} />
          </span>
        </span>
        <Skeleton className="h-3 w-28 max-md:hidden" />
        <Skeleton className="h-5 w-16 rounded-md max-md:hidden" />
        {columns?.actions && <span />}
      </div>
    </li>
  ));
  return (
    <div role="status" aria-label={label} className="overflow-hidden rounded-lg border border-[var(--line)] bg-[var(--surface-1)]">
      <ol>{rows}</ol>
    </div>
  );
}
