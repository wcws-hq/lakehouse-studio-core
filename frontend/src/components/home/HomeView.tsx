// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useState, useTransition, type CSSProperties, type ReactNode } from "react";
import {
  ArrowRight, Database, FileTerminal, GraduationCap, LayoutDashboard, LibraryBig, Lightbulb, NotebookText, Plus, SquareTerminal, Star, Table2, TrendingUp,
  type LucideIcon,
} from "lucide-react";
import { api } from "@/app/lib";
import { READ_ONLY_REASON, useCanChange } from "@/components/auth/session";
import { FeedbackLink } from "@/components/ml/FeedbackLink";
import { HomeCard } from "@/components/onboarding/HomeCard";
import { Button, Chip, EmptyState, IconTile, Skeleton, Spinner, cx, hueColor, hueLine, toast, type Hue } from "@/components/shell";
import { ErrorBanner, errorMessage, localStamp } from "@/components/workspace/ui";
import { ResourceList, ResourceRow, SkeletonRows, relTime, setStarred, type Item } from "./shared";

type Stats = { notebooks: number; queries: number; dashboards: number; schemas: number; tables: number };
type Home = { stats: Stats; resources: Item[] };
type Tab = "suggested" | "favorites" | "popular";

const TABS: { key: Tab; label: string; icon: LucideIcon }[] = [
  { key: "suggested", label: "Suggested", icon: Lightbulb },
  { key: "favorites", label: "Favorites", icon: Star },
  { key: "popular", label: "Popular", icon: TrendingUp },
];
const EMPTY: Record<Tab, { title: string; body: string; art: "folder" | "list" | "chart" }> = {
  suggested: { title: "Nothing to suggest yet", body: "Notebooks, queries, dashboards and catalog objects you open or edit show up here.", art: "folder" },
  favorites: { title: "Quickly return to your favorites", body: "Star a notebook, query, dashboard or table and it waits for you here.", art: "list" },
  popular: { title: "No popular items yet", body: "Items you open often appear here, ranked by how many times you opened them.", art: "chart" },
};

type Entry = { title: string; sub: string; icon: LucideIcon; hue: Hue };

const hueVars = (hue: Hue) => ({ "--h": hueColor(hue), "--hl": hueLine(hue) }) as CSSProperties;

function EntryBody({ e, busy, trailing }: { e: Entry; busy?: boolean; trailing: ReactNode }) {
  const Ico = e.icon;
  return (
    <span className="flex min-h-[68px] items-center gap-3.5 px-4 py-3 text-left">
      <IconTile icon={busy ? <Spinner size={16} className="text-current" /> : <Ico />} hue={e.hue} size="lg" />
      <span className="min-w-0 flex-1">
        <span className="block truncate text-[14px] font-semibold leading-5">{e.title}</span>
        <span className="block truncate text-[12px] leading-4 text-[var(--muted)]">{e.sub}</span>
      </span>
      <span className="flex size-7 shrink-0 items-center justify-center rounded-full text-[var(--muted)] transition-all group-hover/entry:translate-x-0.5 group-hover/entry:bg-[var(--hover)] group-hover/entry:text-[var(--text)]">{trailing}</span>
    </span>
  );
}

const ENTRY_CLASS = "group/entry block w-full cursor-pointer border-b border-[var(--divider)] text-[var(--text)] outline-none transition-colors last:border-b-0 hover:bg-[var(--hover)] focus-visible:bg-[var(--hover)] focus-visible:shadow-[inset_0_0_0_2px_var(--focus)] disabled:opacity-60";

function Panel({ title, hint, children }: { title: string; hint: string; children: ReactNode }) {
  return (
    <section className="overflow-hidden rounded-lg border border-[var(--line)] bg-[var(--surface-1)] shadow-[var(--shadow-card)]">
      <header className="flex h-11 items-center gap-2 border-b border-[var(--line)] bg-[var(--raised)] px-4">
        <h3 className="text-[13px] font-semibold">{title}</h3>
        <span className="text-[12px] text-[var(--muted)]">{hint}</span>
      </header>
      {children}
    </section>
  );
}

export default function HomeView() {
  const router = useRouter();
  const canChange = useCanChange();
  const [tab, setTab] = useState<Tab>("suggested");
  const [nonce, setNonce] = useState(0);
  const [res, setRes] = useState<{ key: string; data?: Home; error?: string } | null>(null);
  const [calling, setCalling] = useState(false);
  const [which, setWhich] = useState("");
  // router.push inside a transition: the tiles stay locked until the next page is shown, then unlock by themselves. The page is kept alive between
  // visits, so a flag that only the error path cleared left every tile disabled the second time Home was opened.
  const [navigating, startNavigation] = useTransition();
  const creating = calling || navigating;

  const key = `${tab}:${nonce}`;
  useEffect(() => {
    let live = true;
    api<Home>(`/api/home?tab=${tab}`)
      .then((data) => { if (live) setRes({ key, data }); })
      .catch((e) => { if (live) setRes({ key, error: errorMessage(e) }); });
    return () => { live = false; };
  }, [tab, key]);
  const cur = res?.key === key ? res : null;
  const stats = res?.data?.stats ?? null;
  const resources = cur?.data?.resources ?? null;
  const loadError = cur?.error ?? null;

  const create = async (name: string, make: () => Promise<string>) => {
    setWhich(name);
    setCalling(true);
    try {
      const href = await make();
      toast.success(`${name[0].toUpperCase()}${name.slice(1)} created`);
      startNavigation(() => router.push(href));
    } catch (e) { toast.error(e); } finally { setCalling(false); }
  };
  const createNode = (kind: "notebook" | "query", label: string) => () => create(kind, async () => {
    const n = await api<{ id: string }>("/api/workspace/nodes", { method: "POST", body: JSON.stringify({ parent_id: "home", name: `${label} ${localStamp()}`, kind }) });
    return kind === "query" ? `/sql?saved=${n.id}` : `/workspace/notebook/${n.id}`;
  });
  const createDashboard = () => create("dashboard", async () => {
    const d = await api<{ id: string }>("/api/dashboards", { method: "POST", body: JSON.stringify({ name: `New dashboard ${localStamp()}` }) });
    return `/dashboards/${d.id}`;
  });

  const toggleStar = async (item: Item) => {
    const next = !item.starred;
    const patch = (list: Item[]) => list.flatMap((i) => (i.id !== item.id || i.kind !== item.kind ? [i] : tab === "favorites" && !next ? [] : [{ ...i, starred: next }]));
    setRes((r) => (r?.data && r.key === key ? { ...r, data: { ...r.data, resources: patch(r.data.resources) } } : r));
    try { await setStarred(item, next); } catch (e) { toast.error(e); setNonce((n) => n + 1); }
  };

  const cards: { label: string; value: number | undefined; icon: LucideIcon; hue: Hue; href: string }[] = [
    { label: "Notebooks", value: stats?.notebooks, icon: NotebookText, hue: "blue", href: "/workspace" },
    { label: "Queries", value: stats?.queries, icon: FileTerminal, hue: "violet", href: "/workspace" },
    { label: "Dashboards", value: stats?.dashboards, icon: LayoutDashboard, hue: "cyan", href: "/dashboards" },
    { label: "Tables", value: stats?.tables, icon: Table2, hue: "emerald", href: "/catalog" },
    { label: "Schemas", value: stats?.schemas, icon: Database, hue: "amber", href: "/catalog" },
  ];
  const create_: (Entry & { run: () => void; key: string })[] = [
    { key: "notebook", title: "Create a notebook", sub: "Python, SQL and Markdown cells in one place", icon: NotebookText, hue: "blue", run: createNode("notebook", "New Notebook") },
    { key: "dashboard", title: "Create a dashboard", sub: "Datasets, charts and filters on a canvas", icon: LayoutDashboard, hue: "cyan", run: createDashboard },
    { key: "query", title: "Create a query", sub: "Save SQL in your workspace and run it", icon: FileTerminal, hue: "violet", run: createNode("query", "New Query") },
  ];
  const explore: (Entry & { href: string })[] = [
    { title: "SQL Editor", sub: "Write and run SQL against the warehouse", icon: SquareTerminal, hue: "blue", href: "/sql" },
    { title: "Catalog", sub: "Browse schemas, tables and columns", icon: LibraryBig, hue: "emerald", href: "/catalog" },
    { title: "Learn", sub: "Courses and hands-on labs on this workspace", icon: GraduationCap, hue: "amber", href: "/learn" },
  ];

  const whenText = (i: Item): string => {
    if (tab === "popular") return `Opened ${i.open_count} ${i.open_count === 1 ? "time" : "times"}`;
    if (i.opened_at) return `Viewed ${relTime(i.opened_at)}`;
    return i.updated_at ? `Modified ${relTime(i.updated_at)}` : "";
  };
  const columns = { when: tab === "popular" ? "Opened" : "Last activity", type: "Type", actions: true };

  return (
    <div className="mx-auto w-full max-w-[1080px] px-6 pb-10 pt-8 text-[13px] leading-[18px] text-[var(--text)] max-md:px-4">
      <header className="flex items-start gap-4">
        <div className="min-w-0 flex-1">
          <h1 className="text-[28px] font-semibold leading-9 tracking-[-0.025em]">
            Welcome to <span className="bg-[image:var(--grad-brand)] bg-clip-text text-transparent [html[data-theme=light]_&]:bg-none [html[data-theme=light]_&]:text-[var(--accent-text)]">Lakehouse Studio</span>
          </h1>
          <p className="mt-1 text-[14px] text-[var(--muted)]">Pick up where you left off, or start something new.</p>
        </div>
        <FeedbackLink area="Home" />
      </header>

      <HomeCard />

      <div className="mt-6 grid grid-cols-5 gap-3 max-md:grid-cols-[repeat(auto-fit,minmax(150px,1fr))]">
        {cards.map((c) => {
          const Ico = c.icon;
          return (
            <Link key={c.label} href={c.href} style={hueVars(c.hue)}
              className="group/stat relative flex h-[84px] items-center gap-2.5 overflow-hidden rounded-lg border border-[var(--line)] bg-[var(--surface-2)] px-3 shadow-[var(--shadow-card)] outline-none transition-all duration-150 hover:-translate-y-0.5 hover:border-[var(--hl)] hover:shadow-[0_10px_28px_-16px_var(--h)] focus-visible:border-[var(--focus)] focus-visible:shadow-[0_0_0_3px_var(--ring)]">
              <IconTile icon={<Ico />} hue={c.hue} size="lg" />
              <span className="flex min-w-0 flex-col gap-0.5">
                <span className="truncate text-[12px] leading-4 text-[var(--muted)]">{c.label}</span>
                {c.value === undefined
                  ? <Skeleton className="my-1 h-5 w-10" />
                  : <span className="text-[22px] font-semibold leading-7 tabular-nums">{c.value}</span>}
              </span>
              <ArrowRight size={14} className="absolute right-2.5 top-2.5 text-[var(--faint)] opacity-0 transition-all group-hover/stat:translate-x-0.5 group-hover/stat:opacity-100" />
            </Link>
          );
        })}
      </div>

      <h2 className="mb-3 mt-8 text-[16px] font-semibold leading-6">Get started</h2>
      <div className="grid grid-cols-2 gap-4 max-md:grid-cols-1">
        <Panel title="Create" hint="in your home folder">
          {create_.map((e) => (
            <button key={e.key} type="button" disabled={creating || !canChange} title={canChange ? undefined : READ_ONLY_REASON} onClick={e.run} className={cx(ENTRY_CLASS, canChange ? "disabled:cursor-wait" : "disabled:cursor-not-allowed")}>
              <EntryBody e={e} busy={creating && which === e.key} trailing={<Plus size={16} />} />
            </button>
          ))}
        </Panel>
        <Panel title="Explore" hint="jump into a workspace area">
          {explore.map((e) => <Link key={e.title} href={e.href} className={ENTRY_CLASS}><EntryBody e={e} trailing={<ArrowRight size={16} />} /></Link>)}
        </Panel>
      </div>

      <div className="mb-3 mt-8 flex flex-wrap items-center gap-3">
        <h2 className="text-[16px] font-semibold leading-6">Your resources</h2>
        <div role="group" aria-label="Resource list" className="flex flex-wrap gap-2">
          {TABS.map((t) => {
            const Ico = t.icon;
            const on = tab === t.key;
            return (
              <Chip key={t.key} selected={on} icon={<Ico />} onClick={() => setTab(t.key)}>{t.label}</Chip>
            );
          })}
        </div>
      </div>

      {loadError ? (
        <div className="flex flex-col items-start gap-3 rounded-lg border border-[var(--line)] bg-[var(--surface-1)] p-4">
          <ErrorBanner message={loadError} />
          <Button size="sm" onClick={() => setNonce((n) => n + 1)}>Retry</Button>
        </div>
      ) : resources === null ? (
        <SkeletonRows count={5} columns={columns} label="Loading your resources" />
      ) : resources.length === 0 ? (
        <div className="rounded-lg border border-dashed border-[var(--line-strong)] bg-[var(--surface-1)]">
          <EmptyState art={EMPTY[tab].art} title={EMPTY[tab].title} description={EMPTY[tab].body} className="py-12"
            action={tab === "favorites" ? undefined : <Button href="/workspace" variant="default">Browse the workspace</Button>} />
        </div>
      ) : (
        <ResourceList columns={columns}>
          {resources.map((i) => <ResourceRow key={`${i.kind}-${i.id}`} item={i} when={whenText(i)} columns={columns} onToggleStar={canChange ? toggleStar : undefined} />)}
        </ResourceList>
      )}
    </div>
  );
}
