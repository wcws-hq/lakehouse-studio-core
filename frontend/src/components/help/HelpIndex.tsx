// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { ArrowRight, BookOpen, Keyboard } from "lucide-react";
import { useRouter, useSearchParams } from "next/navigation";
import { useFetch } from "@/components/admin/ui";
import { Button } from "@/components/shell/Button";
import { EmptyState } from "@/components/shell/EmptyState";
import { IconTile, hueColor } from "@/components/shell/IconTile";
import { PageHeader } from "@/components/shell/Page";
import { Skeleton } from "@/components/shell/Skeleton";
import { groupHue, docIcon } from "./docMeta";
import { groupDocs, useDocs } from "./HelpShell";
import { Highlight } from "./Highlight";
import { openShortcuts } from "./ShortcutsHost";

type Hit = { slug: string; title: string; group: string; heading: string; anchor: string; snippet: string; score: number };
type Found = { query: string; terms: string[]; items: Hit[] };

const CARD_GRID = "grid gap-3 sm:grid-cols-2";

function CardSkeleton() {
  return (
    <div className="flex gap-3 rounded-xl border border-[var(--line)] bg-[var(--surface-1)] p-3.5" aria-hidden>
      <Skeleton className="size-10 rounded-[10px]" />
      <div className="flex flex-1 flex-col gap-2"><Skeleton className="h-4 w-2/5" /><Skeleton className="h-3 w-full" /><Skeleton className="h-3 w-3/4" /></div>
    </div>
  );
}

/** The ranked sections for one query. Mounted with `key={q}`, so every query starts from its own loading state. */
function Results({ q }: { q: string }) {
  const router = useRouter();
  const { data, error } = useFetch<Found>("/api/help/search?q=" + encodeURIComponent(q));
  if (error) return <p role="alert" className="text-[var(--err)]">{error}</p>;
  if (!data) return <div role="status" aria-label="Loading" className="flex max-w-[820px] flex-col gap-3">{Array.from({ length: 4 }, (_, i) => <CardSkeleton key={i} />)}</div>;
  if (data.items.length === 0) {
    return <EmptyState art="search" title="No matches" description={`Nothing in the documentation mentions "${q}". Try fewer or different words.`}
      action={<Button onClick={() => router.push("/help")}>Clear search</Button>} />;
  }
  return (
    <>
      <p role="status" className="mb-3 text-[var(--muted)]">{data.items.length} {data.items.length === 1 ? "result" : "results"}</p>
      <ol className="flex max-w-[820px] flex-col gap-3" aria-label="Search results">
        {data.items.map((h) => {
          const Icon = docIcon(h.slug);
          return (
            <li key={`${h.slug}#${h.anchor}`}>
              <Link data-help-hit href={`/help/${h.slug}${h.anchor ? "#" + h.anchor : ""}`}
                className="group block rounded-xl border border-[var(--line)] bg-[var(--surface-1)] p-3.5 hover:border-[var(--line-strong)] hover:bg-[var(--surface-2)] focus:border-[var(--accent)] focus:outline-none focus-visible:shadow-[0_0_0_3px_var(--ring)]">
                <span className="flex items-center gap-2 text-[12px] text-[var(--muted)]">
                  <IconTile icon={<Icon />} hue={groupHue(h.group)} size="xs" />{h.title}<span aria-hidden>&middot;</span>{h.group}
                </span>
                <span className="mt-1.5 block text-[15px] font-semibold text-[var(--accent-text)] group-hover:underline"><Highlight text={h.heading} terms={data.terms} /></span>
                <span className="mt-0.5 block text-[var(--text)]"><Highlight text={h.snippet} terms={data.terms} /></span>
              </Link>
            </li>
          );
        })}
      </ol>
    </>
  );
}

/** /help: the search results for `?q=`, or the list of documents. */
export function HelpIndex() {
  const q = (useSearchParams().get("q") ?? "").trim();
  const { docs, error } = useDocs();
  return (
    <div>
      <PageHeader icon={<BookOpen />} iconHue="cyan" title={q ? `Search results for "${q}"` : "Help center"}
        breadcrumb={q ? [{ label: "Help center", href: "/help" }, { label: "Search" }] : undefined}
        description={q ? undefined : "Guides for the workspace, administration and deployment."}
        actions={<Button icon={<Keyboard />} onClick={openShortcuts}>Keyboard shortcuts</Button>} />
      {q ? <Results key={q} q={q} /> : error ? <EmptyState art="folder" title="The documentation could not be loaded" description={error} /> : docs === null ? (
        <div role="status" aria-label="Loading" className="flex max-w-[980px] flex-col gap-6">
          {[4, 3].map((n, g) => (
            <div key={g}><Skeleton className="mb-3 h-4 w-32" /><div className={CARD_GRID}>{Array.from({ length: n }, (_, i) => <CardSkeleton key={i} />)}</div></div>
          ))}
        </div>
      ) : docs.length === 0 ? (
        <EmptyState art="folder" title="No documents yet" description="The documentation folder has no pages to show." />
      ) : (
        <div className="flex max-w-[980px] flex-col gap-8">
          {groupDocs(docs).map((g) => {
            const hue = groupHue(g.title);
            return (
              <section key={g.title} aria-label={g.title}>
                <h2 className="mb-3 flex items-center gap-2 text-[12px] font-semibold uppercase leading-4 tracking-[0.08em]" style={{ color: hueColor(hue) }}>
                  <span aria-hidden className="size-1.5 rounded-full" style={{ background: hueColor(hue), boxShadow: `0 0 8px ${hueColor(hue)}` }} />{g.title}
                </h2>
                <div className={CARD_GRID}>
                  {g.items.map((d) => {
                    const Icon = docIcon(d.slug);
                    return (
                      <Link key={d.slug} href={`/help/${d.slug}`}
                        className="group flex gap-3 rounded-xl border border-[var(--line)] bg-[var(--surface-1)] p-3.5 shadow-[var(--shadow-card)] transition-[transform,border-color,background-color] hover:-translate-y-0.5 hover:border-[var(--line-strong)] hover:bg-[var(--surface-2)]">
                        <IconTile icon={<Icon />} hue={hue} size="lg" />
                        <span className="min-w-0 flex-1">
                          <span className="block text-[14px] font-semibold leading-5">{d.title}</span>
                          <span className="mt-0.5 line-clamp-2 text-[var(--muted)]">{d.summary}</span>
                        </span>
                        <ArrowRight size={16} aria-hidden className="mt-1 shrink-0 -translate-x-1 text-[var(--faint)] opacity-0 transition-[opacity,transform] group-hover:translate-x-0 group-hover:opacity-100" />
                      </Link>
                    );
                  })}
                </div>
              </section>
            );
          })}
        </div>
      )}
    </div>
  );
}
