// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useCallback, useEffect, useRef, useState, type KeyboardEvent } from "react";
import { useRouter } from "next/navigation";
import { LayoutDashboard, Search, Table2, User, Workflow, NotebookText, X, type LucideIcon } from "lucide-react";
import { api } from "@/app/lib";
import { apiParams, buildQuery, parseQuery, type Parsed } from "@/components/discover/query";
import { cx } from "./cx";
import { ASSET_ICON } from "./assetIcons";
import { IconButton } from "./IconButton";
import { IconTile, type Hue } from "./IconTile";
import { Skeleton } from "./Skeleton";
import { useBelow } from "./navState";

const TYPE_HUE: Record<string, Hue> = { table: "emerald", view: "emerald", notebook: "violet", job: "rose", pipeline: "rose", dashboard: "amber", query: "cyan", model: "cyan" };

type Hit = { key: string; type: string; title: string; subtitle: string; href: string; assetId?: string };
type DiscoverItem = { asset_id: string; type: string; name: string; fqn: string; owner: string | null; href: string };
type RecentItem = { id: string; kind: string; type: string; name: string; subtitle: string; href: string; opened_at: number | null };

const CHIPS: { id: string; label: string; icon: LucideIcon; type?: string; mine?: boolean }[] = [
  { id: "notebook", label: "Notebooks", icon: NotebookText, type: "notebook" },
  { id: "table", label: "Tables", icon: Table2, type: "table" },
  { id: "job", label: "Jobs", icon: Workflow, type: "job" },
  { id: "dashboard", label: "Dashboards", icon: LayoutDashboard, type: "dashboard" },
  { id: "mine", label: "My assets", icon: User, mine: true },
];

const isMac = () => typeof navigator !== "undefined" && /Mac|iPhone|iPad/.test(navigator.platform);

/** What the typed text asks for: `key:value` tokens (`type:table owner:me tag:pii`, as documented for Databricks search) plus the chip, which wins over a typed type or owner. */
function effectiveFilters(term: string, chip: string | null): Parsed {
  const p = parseQuery(term);
  const c = CHIPS.find((x) => x.id === chip);
  if (c?.type) p.type = c.type;
  if (c?.mine) p.owner = "me";
  return p;
}

/**
 * Top bar search. Focus it (click, or Cmd/Ctrl+P anywhere) to see your recents; type to search every asset through
 * /api/discover/search. Arrow keys move, Enter opens, Cmd/Ctrl+Enter opens the full results page in a new tab.
 */
export function GlobalSearch() {
  const router = useRouter();
  const root = useRef<HTMLDivElement>(null);
  const input = useRef<HTMLInputElement>(null);
  const [q, setQ] = useState("");
  const [open, setOpen] = useState(false);
  const [chip, setChip] = useState<string | null>(null);
  const [hits, setHits] = useState<Hit[]>([]);
  const [recents, setRecents] = useState<Hit[] | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [cursor, setCursor] = useState(-1);
  const narrow = useBelow("md");
  const [mobile, setMobile] = useState(false); // narrow windows: the search box is an icon that expands into a bar over the top bar
  const expanded = narrow && mobile;
  const seq = useRef(0);
  const term = q.trim();

  // Cmd/Ctrl+P focuses the box from anywhere in the app.
  useEffect(() => {
    const onKey = (e: globalThis.KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && !e.shiftKey && !e.altKey && e.key.toLowerCase() === "p") {
        e.preventDefault();
        if (narrow) setMobile(true);
        input.current?.focus();
        input.current?.select();
        setOpen(true);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [narrow]);

  useEffect(() => {
    if (!expanded) return;
    input.current?.focus();
    return () => setMobile(false);
  }, [expanded]);

  useEffect(() => {
    if (!open && !expanded) return;
    const down = (e: MouseEvent) => { if (!root.current?.contains(e.target as Node)) { setOpen(false); setMobile(false); } };
    document.addEventListener("mousedown", down);
    return () => document.removeEventListener("mousedown", down);
  }, [open, expanded]);

  // Recents are fetched each time the box opens so they reflect what you just viewed.
  useEffect(() => {
    if (!open) return;
    let live = true;
    api<{ items: RecentItem[] }>("/api/home/recents").then((h) => {
      if (live) setRecents(h.items.slice(0, 8).map((r) => ({ key: `recent:${r.kind}:${r.id}`, type: r.type || r.kind, title: r.name, subtitle: r.subtitle, href: r.href })));
    }).catch(() => { if (live) setRecents([]); });
    return () => { live = false; };
  }, [open]);

  useEffect(() => {
    if (!term && !chip) return;
    const id = ++seq.current;
    const t = setTimeout(async () => {
      setLoading(true);
      setError(null);
      try {
        // A domain filter needs the domain list the full page loads, so the dropdown leaves it to the full page.
        const sp = apiParams({ ...effectiveFilters(term, chip), domain: "" }, [], "relevance", 0, 8);
        const r = await api<{ items: DiscoverItem[] }>(`/api/discover/search?${sp}`);
        if (id !== seq.current) return;
        setHits(r.items.map((a) => ({ key: a.asset_id, assetId: a.asset_id, type: a.type, title: a.name, subtitle: a.fqn, href: a.href })));
        setCursor(-1);
      } catch (e) {
        if (id === seq.current) { setHits([]); setError((e as Error).message); }
      }
      if (id === seq.current) setLoading(false);
    }, 160);
    return () => clearTimeout(t);
  }, [term, chip]);

  const searching = term !== "" || chip !== null;
  const list = searching ? hits : (recents ?? []);
  const fullPage = `/discover?${new URLSearchParams({ q: buildQuery(effectiveFilters(term, chip)) })}`;

  const go = useCallback((href: string, newTab?: boolean) => {
    setOpen(false);
    setMobile(false);
    input.current?.blur();
    if (newTab) window.open(href, "_blank", "noopener"); else router.push(href);
  }, [router]);
  const openHit = (h: Hit, newTab?: boolean) => {
    if (h.assetId) api("/api/discover/open", { method: "POST", body: JSON.stringify({ asset_id: h.assetId }) }).catch(() => {});
    go(h.href, newTab);
  };

  const onKey = (e: KeyboardEvent) => {
    if (e.key === "Escape") { setOpen(false); setMobile(false); input.current?.blur(); return; }
    if (e.key === "ArrowDown") { e.preventDefault(); setCursor((c) => Math.min(list.length - 1, c + 1)); }
    else if (e.key === "ArrowUp") { e.preventDefault(); setCursor((c) => Math.max(-1, c - 1)); }
    else if (e.key === "Enter") {
      e.preventDefault();
      const newTab = e.metaKey || e.ctrlKey;
      if (cursor >= 0 && list[cursor] && !newTab) openHit(list[cursor]);
      else if (searching) go(fullPage, newTab);
    }
  };

  return (
    <>
      <IconButton label="Search" icon={<Search />} tooltip={false} onClick={() => setMobile(true)} className="size-10 md:hidden" />
      <div ref={root} data-tour="search" className={cx("relative mx-auto w-full max-w-[560px]", expanded ? "max-md:fixed max-md:inset-x-0 max-md:top-0 max-md:z-[70] max-md:max-w-none max-md:bg-[var(--shell)]" : "max-md:hidden")}>
        <div className={cx("flex h-9 items-center gap-2 border bg-[var(--surface-2)] px-3", open ? "rounded-t-xl border-[var(--accent)] border-b-transparent shadow-[0_0_0_3px_var(--ring)]" : "rounded-xl border-[var(--control-border)] hover:border-[var(--muted)]", "max-md:h-12 max-md:rounded-none max-md:border-0 max-md:bg-transparent max-md:shadow-none")}>
          <Search size={16} className="shrink-0 text-[var(--muted)]" />
          <input ref={input} value={q} role="combobox" aria-expanded={open} aria-controls="ls-global-search-results" aria-autocomplete="list" aria-activedescendant={open && cursor >= 0 && list[cursor] ? `ls-global-search-opt-${cursor}` : undefined} aria-label="Search" placeholder="Search data, notebooks, recents, and more..."
            onChange={(e) => { setQ(e.target.value); setOpen(true); }} onFocus={() => setOpen(true)} onKeyDown={onKey}
            className="h-full min-w-0 flex-1 bg-transparent text-[13px] outline-none placeholder:text-[var(--muted)]" />
          {q ? (
            <button type="button" aria-label="Clear search" onClick={() => { setQ(""); setChip(null); input.current?.focus(); }} className="flex text-[var(--muted)] hover:text-[var(--text)]"><X size={16} /></button>
          ) : (
            <kbd className="shrink-0 rounded-md border border-[var(--line-strong)] bg-[var(--tag-bg)] px-1.5 text-[11px] font-medium leading-5 text-[var(--muted)] max-md:hidden">{isMac() ? "\u2318 P" : "Ctrl P"}</kbd>
          )}
          <button type="button" aria-label="Close search" onClick={() => { setOpen(false); setMobile(false); input.current?.blur(); }} className="-mr-2 flex size-10 shrink-0 items-center justify-center text-[var(--muted)] hover:text-[var(--text)] md:hidden"><X size={16} /></button>
        </div>
        {open && (
          <div className="ls-fade absolute left-0 right-0 top-full z-[65] overflow-hidden rounded-b-xl border border-t-0 border-[var(--accent)] bg-[var(--panel)] shadow-[var(--shadow-menu)] max-md:rounded-none max-md:border-x-0 max-md:border-t max-md:border-t-[var(--line)]">
            <div className="flex flex-wrap gap-2 px-2 pb-2 pt-1">
              {CHIPS.map((c) => (
                <button key={c.id} type="button" aria-pressed={chip === c.id} onClick={() => { setChip(chip === c.id ? null : c.id); input.current?.focus(); }}
                  className={cx("inline-flex h-6 items-center gap-1.5 rounded-full border px-2.5 text-[13px] hover:bg-[var(--hover)]", chip === c.id ? "border-[var(--accent-line)] bg-[var(--accent-bg)] text-[var(--accent-text)]" : "border-[var(--control-border)]")}>
                  <c.icon size={16} className="text-current" />{c.label}
                </button>
              ))}
            </div>
            <div className="mx-2 h-px bg-[var(--divider)]" />
            <div id="ls-global-search-results" role="listbox" aria-label="Search results" className="max-h-[360px] overflow-auto py-1 max-md:max-h-[min(360px,calc(100dvh-10rem))]">
              {!searching && <div className="px-3 pb-1 pt-1 text-[12px] text-[var(--muted)]">Recents</div>}
              {(loading && searching) || (!searching && recents === null) ? (
                [0, 1, 2].map((i) => (
                  <div key={i} className="flex h-[49px] items-center gap-3 px-3">
                    <Skeleton className="size-8 rounded-lg" />
                    <div className="flex-1 space-y-2"><Skeleton className="h-3 w-44" /><Skeleton className="h-3 w-80 max-w-full" /></div>
                  </div>
                ))
              ) : error ? (
                <div className="px-3 py-3 text-[var(--err)]">Search failed: {error}</div>
              ) : list.length === 0 ? (
                <div className="px-3 py-3 text-[var(--muted)]">{searching ? "No matches. Try different words or remove the filter." : "Nothing opened yet. Start typing to search your workspace."}</div>
              ) : list.map((h, i) => {
                const Icon = ASSET_ICON[h.type] ?? Search;
                return (
                  <div key={h.key} id={`ls-global-search-opt-${i}`} role="option" aria-selected={i === cursor} onMouseEnter={() => setCursor(i)} onClick={(e) => openHit(h, e.metaKey || e.ctrlKey)}
                    className={cx("mx-1 flex h-[49px] cursor-pointer items-center gap-3 rounded-lg px-2", i === cursor && "bg-[var(--hover)]")}>
                    <IconTile icon={<Icon size={16} />} hue={TYPE_HUE[h.type] ?? "blue"} />
                    <span className="min-w-0 flex-1">
                      <span className="block truncate font-semibold">{h.title}</span>
                      <span className="block truncate text-[12px] text-[var(--muted)]">{h.subtitle}</span>
                    </span>
                    <span className="shrink-0 text-[12px] capitalize text-[var(--muted)]">{h.type.replace("_", " ")}</span>
                  </div>
                );
              })}
            </div>
            <div className="flex h-10 items-center gap-3 border-t border-[var(--divider)] px-3">
              <Search size={16} className="text-[var(--faint)]" />
              <button type="button" onClick={() => go(searching ? fullPage : "/discover")} className="min-w-0 flex-1 truncate text-left hover:underline">
                {term ? `Show all results for '${term}' in a full page` : "Open search in a full page"}
              </button>
              <span className="flex items-center gap-2 text-[12px] text-[var(--muted)] max-xl:hidden">
                <kbd className="rounded-md border border-[var(--line-strong)] bg-[var(--tag-bg)] px-1.5 py-0.5 font-sans text-[var(--text)]">{isMac() ? "\u2318" : "Ctrl"} + Enter</kbd>Open in a new tab
              </span>
            </div>
          </div>
        )}
      </div>
    </>
  );
}
