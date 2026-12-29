// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { createContext, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { BookOpen, Keyboard } from "lucide-react";
import { useFetch } from "@/components/admin/ui";
import { SearchInput } from "@/components/shell/Input";
import { Skeleton } from "@/components/shell/Skeleton";
import { cx } from "@/components/shell/cx";
import { hueColor } from "@/components/shell/IconTile";
import { groupHue } from "./docMeta";
import { openShortcuts } from "./ShortcutsHost";

type DocSummary = { slug: string; title: string; group: string; summary: string };
type DocList = { items: DocSummary[]; missing: string[] };

type DocsState = { docs: DocSummary[] | null; error: string | null };
const DocsContext = createContext<DocsState>({ docs: null, error: null });
/** The documents in display order, loaded once by the shell: `docs` is null while loading or when the list could not be loaded (then `error` says why). */
export const useDocs = () => useContext(DocsContext);

/** The documents split into their groups, in display order. */
export function groupDocs(docs: DocSummary[]) {
  const groups: { title: string; items: DocSummary[] }[] = [];
  for (const d of docs) {
    const last = groups[groups.length - 1];
    if (last?.title === d.group) last.items.push(d); else groups.push({ title: d.group, items: [d] });
  }
  return groups;
}

const SEARCH_DELAY_MS = 250;

const NAV_ITEM = "relative flex items-center gap-2 rounded-md px-2.5 py-1.5 text-[13px] hover:bg-[var(--hover)]";
const NAV_ON = "bg-[var(--nav-active)] font-medium text-[var(--text)] before:absolute before:left-0 before:top-1.5 before:h-4 before:w-[3px] before:rounded-r-full before:bg-[image:var(--grad-primary)] before:shadow-[0_0_10px_var(--accent)]";
const NAV_OFF = "text-[var(--muted)] hover:text-[var(--text)]";

/** The Help center frame: search box and the table of contents on the left, the page on the right. */
export function HelpShell({ children }: { children: ReactNode }) {
  const router = useRouter();
  const path = usePathname();
  const params = useSearchParams();
  const { data, error } = useFetch<DocList>("/api/help/docs");
  const urlQ = params.get("q") ?? "";
  const [text, setText] = useState(urlQ);
  const pushed = useRef(urlQ);  // the query this component last wrote to the address, so Back and Forward are told apart from typing

  useEffect(() => {
    if (path === "/help" && urlQ !== pushed.current) {
      pushed.current = urlQ;
      setText(urlQ);
    }
  }, [path, urlQ]);

  useEffect(() => {
    const term = text.trim();
    if (term === pushed.current) return;
    const t = setTimeout(() => {
      pushed.current = term;
      if (term) router.push("/help?q=" + encodeURIComponent(term));
      else if (path === "/help") router.replace("/help");
    }, SEARCH_DELAY_MS);
    return () => clearTimeout(t);
  }, [text, path, router]);

  // "/" jumps to the search box, like the lists elsewhere in the app.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "/" || e.metaKey || e.ctrlKey || e.altKey || e.defaultPrevented) return;
      const t = e.target as HTMLElement;
      if (t.isContentEditable || ["INPUT", "TEXTAREA", "SELECT"].includes(t.tagName)) return;
      e.preventDefault();
      document.getElementById("help-search")?.focus();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  const docs = data?.items ?? null;
  const state = useMemo(() => ({ docs, error }), [docs, error]);

  return (
    <div className="mx-auto flex min-h-full max-w-[1320px] gap-8 px-6 py-6">
      <aside className="sticky top-6 hidden max-h-[calc(100vh-7rem)] w-[248px] shrink-0 self-start overflow-auto md:block" aria-label="Documentation">
        <SearchInput id="help-search" value={text} onValueChange={setText} placeholder="Search the docs" aria-label="Search the docs" wrapperClassName="w-full" maxLength={200}
          onKeyDown={(e) => {
            if (e.key === "Enter") { const term = text.trim(); if (term) { pushed.current = term; router.push("/help?q=" + encodeURIComponent(term)); } }
            else if (e.key === "ArrowDown") { e.preventDefault(); document.querySelector<HTMLElement>("[data-help-hit]")?.focus(); }
            else if (e.key === "Escape") setText("");
          }} />
        <p className="mb-4 mt-1.5 text-[12px] text-[var(--muted)]">Press <kbd className="rounded border border-[var(--line-strong)] bg-[var(--surface-3)] px-1 text-[11px] text-[var(--text)]">/</kbd> to search.</p>
        <nav className="flex flex-col gap-4 pb-4" aria-label="Documents">
          <Link href="/help" aria-current={path === "/help" ? "page" : undefined} className={cx(NAV_ITEM, path === "/help" ? NAV_ON : NAV_OFF)}>
            <BookOpen size={14} aria-hidden />Help center
          </Link>
          {docs === null && !error && (
            <div role="status" aria-label="Loading" className="flex flex-col gap-2 px-2.5">
              {[60, 80, 70, 90, 55, 75, 65].map((w, i) => <Skeleton key={i} className="h-4" style={{ width: `${w}%` }} />)}
            </div>
          )}
          {error && <p role="alert" className="px-2 text-[var(--err)]">{error}</p>}
          {groupDocs(docs ?? []).map((g) => (
            <div key={g.title}>
              <div className="flex items-center gap-2 px-2.5 pb-1 text-[11px] font-semibold uppercase leading-4 tracking-[0.08em]" style={{ color: hueColor(groupHue(g.title)) }}>
                <span aria-hidden className="size-1.5 rounded-full" style={{ background: hueColor(groupHue(g.title)), boxShadow: `0 0 8px ${hueColor(groupHue(g.title))}` }} />
                {g.title}
              </div>
              {g.items.map((d) => (
                <Link key={d.slug} href={`/help/${d.slug}`} aria-current={path === `/help/${d.slug}` ? "page" : undefined}
                  className={cx(NAV_ITEM, path === `/help/${d.slug}` ? NAV_ON : NAV_OFF)}>{d.title}</Link>
              ))}
            </div>
          ))}
          <button type="button" onClick={openShortcuts} className={cx(NAV_ITEM, NAV_OFF, "cursor-pointer text-left")}>
            <Keyboard size={14} aria-hidden />Keyboard shortcuts<kbd className="ml-auto rounded border border-[var(--line-strong)] bg-[var(--surface-3)] px-1 text-[11px] text-[var(--text)]">?</kbd>
          </button>
        </nav>
      </aside>
      <div className="min-w-0 flex-1">
        <DocsContext.Provider value={state}>{children}</DocsContext.Provider>
      </div>
    </div>
  );
}
