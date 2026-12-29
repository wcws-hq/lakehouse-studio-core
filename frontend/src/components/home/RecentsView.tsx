// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useRef, useState } from "react";
import { Clock } from "lucide-react";
import { api } from "@/app/lib";
import { Button, EmptyState, Page, PageHeader, SearchInput, Select } from "@/components/shell";
import { FILTER_OPTION, FilterButton, FilterCheck } from "@/components/workspace/BrowserFilters";
import { ErrorBanner, errorMessage } from "@/components/workspace/ui";
import { ResourceList, ResourceRow, SkeletonRows, relTime, type Item, type Kind } from "./shared";

type Within = "anytime" | "24h" | "7d";

const TYPES: { key: Kind; label: string }[] = [
  { key: "notebook", label: "Notebooks" },
  { key: "query", label: "Queries" },
  { key: "dashboard", label: "Dashboards" },
  { key: "table", label: "Tables" },
  { key: "view", label: "Views" },
  { key: "schema", label: "Schemas" },
  { key: "catalog", label: "Catalogs" },
  { key: "volume", label: "Volumes" },
  { key: "function", label: "Functions" },
];
const WITHIN: { value: Within; label: string }[] = [
  { value: "anytime", label: "Anytime" },
  { value: "24h", label: "Within 24 hours" },
  { value: "7d", label: "Within 7 days" },
];
const COLUMNS = { when: "Last viewed", type: "Type" };

function summarizeTypes(types: Kind[]): string | null {
  if (types.length === 0) return null;
  const first = TYPES.find((t) => t.key === types[0])?.label;
  return types.length === 1 ? `${first}` : `${first} +${types.length - 1}`;
}

export default function RecentsView() {
  const [q, setQ] = useState("");
  const [types, setTypes] = useState<Kind[]>([]);
  const [within, setWithin] = useState<Within>("anytime");
  const [res, setRes] = useState<{ key: string; items?: Item[]; error?: string } | null>(null);
  const [retry, setRetry] = useState(0);
  const searchBox = useRef<HTMLDivElement>(null);

  const query = new URLSearchParams({ q, types: types.join(","), within }).toString();
  const key = `${query}#${retry}`;
  useEffect(() => {
    let live = true;
    const timer = setTimeout(() => {
      api<{ items: Item[] }>(`/api/home/recents?${query}`)
        .then((r) => { if (live) setRes({ key, items: r.items }); })
        .catch((e) => { if (live) setRes({ key, error: errorMessage(e) }); });
    }, q ? 250 : 0);
    return () => { live = false; clearTimeout(timer); };
  }, [q, query, key]);
  const cur = res?.key === key ? res : null;
  const items = cur?.items ?? null;
  const error = cur?.error ?? null;

  useEffect(() => {
    const slash = (e: globalThis.KeyboardEvent) => {
      const t = e.target as HTMLElement;
      if (e.key !== "/" || e.metaKey || e.ctrlKey || t.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName)) return;
      e.preventDefault();
      searchBox.current?.querySelector("input")?.focus();
    };
    document.addEventListener("keydown", slash);
    return () => document.removeEventListener("keydown", slash);
  }, []);

  const filtered = q !== "" || types.length > 0 || within !== "anytime";
  const reset = () => { setQ(""); setTypes([]); setWithin("anytime"); };

  return (
    <Page maxWidth={1200} className="px-6 pb-10 pt-6">
      <PageHeader title="Recents" icon={<Clock />} iconHue="cyan" description="Notebooks, queries, dashboards and catalog objects you opened, newest first." />

      <div className="mb-4 flex flex-wrap items-center gap-2">
        <div ref={searchBox} onKeyDown={(e) => { if (e.key === "Escape" && q) { e.stopPropagation(); setQ(""); } }}>
          <SearchInput value={q} onValueChange={setQ} placeholder="Search recents" aria-label="Search recents" wrapperClassName="w-[320px]" />
        </div>
        <FilterButton name="Type" summary={summarizeTypes(types)} onClear={() => setTypes([])}>
          {() => TYPES.map((t) => {
            const on = types.includes(t.key);
            return (
              <button key={t.key} type="button" role="option" aria-selected={on} onClick={() => setTypes(on ? types.filter((k) => k !== t.key) : [...types, t.key])} className={FILTER_OPTION}>
                <FilterCheck on={on} />
                {t.label}
              </button>
            );
          })}
        </FilterButton>
        <Select value={within} onChange={setWithin} options={WITHIN} aria-label="Last viewed" className="w-[200px]" prefix={<span className="text-[var(--muted)]">Last viewed</span>} />
        {filtered && <Button variant="link" onClick={reset}>Reset filters</Button>}
      </div>

      {error ? (
        <div className="flex flex-col items-start gap-3 rounded-lg border border-[var(--line)] bg-[var(--surface-1)] p-4">
          <ErrorBanner message={error} />
          <Button size="sm" onClick={() => setRetry((n) => n + 1)}>Retry</Button>
        </div>
      ) : items === null ? (
        <SkeletonRows count={10} columns={COLUMNS} label="Loading recents" />
      ) : items.length === 0 ? (
        <div className="rounded-lg border border-dashed border-[var(--line-strong)] bg-[var(--surface-1)]">
          <EmptyState art={filtered ? "search" : "list"} className="py-14" title={filtered ? "No recents match your filters" : "Nothing opened yet"}
            description={filtered ? "Try a different search or widen the filters." : "Notebooks, queries, dashboards and catalog objects you open show up here."}
            action={filtered ? <Button onClick={reset}>Reset filters</Button> : <Button href="/workspace">Browse the workspace</Button>} />
        </div>
      ) : (
        <ResourceList columns={COLUMNS}>
          {items.map((i) => <ResourceRow key={`${i.kind}-${i.id}`} item={i} when={relTime(i.opened_at ?? 0)} columns={COLUMNS} />)}
        </ResourceList>
      )}
    </Page>
  );
}
