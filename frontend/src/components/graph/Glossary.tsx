// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { BookOpen, Plus } from "lucide-react";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { useCallback, useEffect, useState } from "react";
import { api } from "@/app/lib";
import { Badge, Button, EmptyState, SearchInput, Skeleton, cx } from "@/components/shell";
import TermDialog from "./TermDialog";
import TermPanel from "./TermPanel";
import type { Term } from "./types";
import { usePermissions } from "./useGraph";

const STATUS_FILTERS = [{ value: "", label: "All" }, { value: "approved", label: "Approved" }, { value: "draft", label: "Draft" }];

export default function Glossary() {
  const router = useRouter();
  const pathname = usePathname();
  const params = useSearchParams();
  const { canWrite } = usePermissions();
  const selected = params.get("term");
  const [q, setQ] = useState("");
  const [status, setStatus] = useState("");
  const [terms, setTerms] = useState<Term[] | null>(null);
  const [failed, setFailed] = useState(false);
  const [rev, setRev] = useState(0);
  const [creating, setCreating] = useState(false);

  useEffect(() => {
    let live = true;
    const t = setTimeout(() => {
      const qs = new URLSearchParams();
      if (q.trim()) qs.set("q", q.trim());
      if (status) qs.set("status", status);
      api<{ items: Term[] }>(`/api/graph/glossary?${qs}`).then((r) => { if (live) { setTerms(r.items); setFailed(false); } }).catch(() => { if (live) { setTerms([]); setFailed(true); } });
    }, q ? 200 : 0);
    return () => { live = false; clearTimeout(t); };
  }, [q, status, rev]);

  const select = useCallback((id: string | null) => {
    const next = new URLSearchParams({ tab: "glossary" });
    if (id) next.set("term", id);
    router.replace(`${pathname}?${next}`);
  }, [router, pathname]);

  const changed = useCallback(() => setRev((r) => r + 1), []);
  const filtering = !!q.trim() || !!status;

  return (
    <div className="grid min-h-full grid-cols-1 gap-4 p-4 lg:grid-cols-[360px_minmax(0,1fr)]">
      <aside className="flex min-h-0 flex-col rounded-xl border border-[var(--divider)] bg-[var(--panel)]">
        <div className="space-y-2 border-b border-[var(--divider)] p-3">
          <div className="flex items-center gap-2">
            <SearchInput aria-label="Search glossary" wrapperClassName="flex-1" value={q} onValueChange={setQ} placeholder="Search terms" />
            {canWrite && <Button variant="primary" icon={<Plus />} onClick={() => setCreating(true)}>New term</Button>}
          </div>
          <div className="flex gap-1.5" role="group" aria-label="Filter by status">
            {STATUS_FILTERS.map((f) => (
              <button key={f.value} type="button" aria-pressed={status === f.value} onClick={() => setStatus(f.value)}
                className={cx("h-6 cursor-pointer rounded-full border px-2.5 text-[12px]", status === f.value ? "border-[var(--accent-line)] bg-[var(--accent-bg)] text-[var(--accent-text)]" : "border-[var(--control-border)] hover:bg-[var(--hover)]")}>
                {f.label}
              </button>
            ))}
          </div>
        </div>
        <div className="max-h-[70vh] min-h-[200px] flex-1 overflow-auto">
          {terms === null ? (
            <div className="space-y-2 p-3">{[0, 1, 2, 3].map((i) => <Skeleton key={i} className="h-8 w-full" />)}</div>
          ) : failed ? (
            <EmptyState compact icon={<BookOpen />} title="Terms could not be loaded" description="Check your connection and try again."
              action={<Button onClick={changed}>Try again</Button>} />
          ) : terms.length === 0 ? (
            <EmptyState compact icon={<BookOpen />} title={filtering ? "No matching terms" : "No terms yet"}
              description={filtering ? "Try a different search or status." : "A glossary gives business concepts one shared definition and links them to the assets that use them."}
              action={!filtering && canWrite ? <Button variant="primary" icon={<Plus />} onClick={() => setCreating(true)}>New term</Button> : undefined} />
          ) : (
            <ul role="listbox" aria-label="Glossary terms">
              {terms.map((t) => (
                <li key={t.id} role="option" aria-selected={t.id === selected}>
                  <button type="button" onClick={() => select(t.id)} style={{ paddingLeft: 12 + (t.depth ?? 0) * 16 }}
                    className={cx("flex w-full cursor-pointer items-center gap-2 py-2 pr-3 text-left hover:bg-[var(--hover)]", t.id === selected && "bg-[var(--selected)]")}>
                    <span className="min-w-0 flex-1 truncate text-[13px]">{t.name}</span>
                    <Badge tone={t.status === "approved" ? "ok" : "neutral"}>{t.status === "approved" ? "Approved" : "Draft"}</Badge>
                    <span className="w-6 text-right text-[12px] tabular-nums text-[var(--muted)]" title="Linked assets">{t.asset_count}</span>
                  </button>
                </li>
              ))}
            </ul>
          )}
        </div>
      </aside>

      <section className="min-h-[300px] rounded-xl border border-[var(--divider)] bg-[var(--panel)]" aria-label="Term">
        {selected ? <TermPanel id={selected} rev={rev} canWrite={canWrite} onSelect={select} onChanged={changed} />
          : <EmptyState icon={<BookOpen />} title="Select a term" description="Pick a term on the left to see its definition and the assets linked to it." />}
      </section>

      {creating && <TermDialog onClose={() => setCreating(false)} onSaved={(id) => { setCreating(false); changed(); select(id); }} />}
    </div>
  );
}
