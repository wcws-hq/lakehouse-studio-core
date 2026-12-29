// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { useEffect, useState } from "react";
import { ArrowLeft, ChevronLeft, ChevronRight } from "lucide-react";
import { useFetch } from "@/components/admin/ui";
import { Breadcrumb } from "@/components/shell/Breadcrumb";
import { Button } from "@/components/shell/Button";
import { EmptyState } from "@/components/shell/EmptyState";
import { Skeleton } from "@/components/shell/Skeleton";
import { cx } from "@/components/shell/cx";
import { DocMarkdown } from "./DocMarkdown";
import { useDocs } from "./HelpShell";

type Ref = { slug: string; title: string } | null;
type Doc = { slug: string; title: string; group: string; markdown: string; headings: { level: number; text: string; anchor: string }[]; prev: Ref; next: Ref };

/** The heading of the outline that is currently at the top of the page. */
function useActiveHeading(ids: string[], doc: string | undefined) {
  const [active, setActive] = useState("");
  useEffect(() => {
    if (!doc || ids.length === 0) return;
    const visible = new Set<string>();
    const obs = new IntersectionObserver((entries) => {
      for (const e of entries) { if (e.isIntersecting) visible.add(e.target.id); else visible.delete(e.target.id); }
      const first = ids.find((id) => visible.has(id));
      if (first) setActive(first);
    }, { rootMargin: "0px 0px -70% 0px" });
    for (const id of ids) { const el = document.getElementById(id); if (el) obs.observe(el); }
    return () => obs.disconnect();
  }, [ids, doc]);
  return active;
}

function Pager({ prev, next }: { prev: Ref; next: Ref }) {
  const card = "flex flex-1 flex-col rounded-xl border border-[var(--line)] bg-[var(--surface-1)] p-3 hover:border-[var(--line-strong)] hover:bg-[var(--surface-2)]";
  return (
    <nav aria-label="Previous and next document" className="mt-10 flex max-w-[820px] gap-3 border-t border-[var(--divider)] pt-4">
      {prev ? <Link href={`/help/${prev.slug}`} className={card}><span className="flex items-center gap-1 text-[12px] text-[var(--muted)]"><ChevronLeft size={14} aria-hidden />Previous</span><span className="font-medium">{prev.title}</span></Link> : <span className="flex-1" />}
      {next ? <Link href={`/help/${next.slug}`} className={cx(card, "items-end text-right")}><span className="flex items-center gap-1 text-[12px] text-[var(--muted)]">Next<ChevronRight size={14} aria-hidden /></span><span className="font-medium">{next.title}</span></Link> : <span className="flex-1" />}
    </nav>
  );
}

/** Placeholder with the shape of a document: breadcrumb, title and a few paragraphs. */
function DocSkeleton() {
  return (
    <div role="status" aria-label="Loading" className="flex max-w-[820px] flex-col gap-3">
      <Skeleton className="mb-1 h-4 w-64" />
      <Skeleton className="mb-3 h-8 w-2/5" />
      {[[100, 96, 88, 60], [100, 92, 70], [100, 98, 84, 100, 45]].map((lines, g) => (
        <div key={g} className="mb-3 flex flex-col gap-2">{lines.map((w, i) => <Skeleton key={i} className="h-3.5" style={{ width: `${w}%` }} />)}</div>
      ))}
    </div>
  );
}

/** /help/<slug>: the rendered document, an outline of its headings and links to the neighbouring documents. Mounted with `key={slug}`. */
export function DocView({ slug }: { slug: string }) {
  const { data, error } = useFetch<Doc>(`/api/help/docs/${encodeURIComponent(slug)}`);
  const { docs } = useDocs();
  const doc = data?.slug === slug ? data : null;
  const ids = (doc?.headings ?? []).filter((h) => h.level <= 3).map((h) => h.anchor);
  const active = useActiveHeading(ids, doc?.slug);

  // The headings exist only once the document has loaded, so the browser cannot scroll to #anchor by itself.
  useEffect(() => {
    if (!doc) return;
    let id = window.location.hash.slice(1);
    try { id = decodeURIComponent(id); } catch { /* a hash that is not valid percent-encoding is used as typed */ }
    if (id) document.getElementById(id)?.scrollIntoView();
    else document.getElementById("main")?.scrollTo({ top: 0 });
  }, [doc]);

  if (error) {
    const unknown = docs !== null && !docs.some((d) => d.slug === slug);
    return (
      <EmptyState art="search" title={unknown ? "Document not found" : "This document could not be opened"}
        description={unknown ? <>There is no document called <code className="break-all">{slug}</code>.</> : error}
        action={<Button variant="primary" href="/help" icon={<ArrowLeft />}>Back to the Help center</Button>} />
    );
  }
  if (!doc) return <DocSkeleton />;
  return (
    <div className="flex gap-8">
      <article className="min-w-0 flex-1">
        <Breadcrumb className="mb-4" items={[{ label: "Help center", href: "/help" }, { label: doc.group }, { label: doc.title }]} />
        <DocMarkdown markdown={doc.markdown} />
        <Pager prev={doc.prev} next={doc.next} />
      </article>
      {doc.headings.some((h) => h.level <= 3) && (
        <aside className="sticky top-6 hidden max-h-[calc(100vh-7rem)] w-[208px] shrink-0 self-start overflow-auto xl:block" aria-label="On this page">
          <div className="mb-2 text-[12px] font-semibold uppercase tracking-[0.08em] text-[var(--muted)]">On this page</div>
          <ul className="flex flex-col border-l border-[var(--divider)]">
            {doc.headings.filter((h) => h.level <= 3).map((h) => (
              <li key={h.anchor}>
                <a href={`#${h.anchor}`} aria-current={active === h.anchor ? "location" : undefined}
                  className={cx("-ml-px block border-l-2 py-1 text-[13px] leading-5 hover:text-[var(--text)]", h.level === 3 ? "pl-6" : "pl-3",
                    active === h.anchor ? "border-[var(--accent)] font-medium text-[var(--text)]" : "border-transparent text-[var(--muted)]")}>{h.text}</a>
              </li>
            ))}
          </ul>
        </aside>
      )}
    </div>
  );
}
