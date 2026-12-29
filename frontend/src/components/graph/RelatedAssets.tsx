// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Network } from "lucide-react";
import Link from "next/link";
import { useEffect, useState } from "react";
import { api } from "@/app/lib";
import { SkeletonText } from "@/components/shell";
import { styleOf } from "./kinds";
import type { GraphNode, Related } from "./types";

type Response = { node: GraphNode | null; related: Related | Record<string, never> };
type Loaded = { key: string; data: Response | null };
type Row = GraphNode & { joins?: number; score?: number; count?: number };

function rowHref(n: Row): string {
  if (n.kind === "term" && typeof n.props.term_id === "string") return `/graph?tab=glossary&term=${encodeURIComponent(n.props.term_id)}`;
  return n.href ?? `/graph?node=${encodeURIComponent(n.id)}`;
}

function extra(n: Row): string | null {
  if (n.joins !== undefined) return `${n.joins} join${n.joins === 1 ? "" : "s"}`;
  if (n.score !== undefined) return `${Math.round(n.score * 100)}%`;
  if (n.count !== undefined) return `${n.count} read${n.count === 1 ? "" : "s"}`;
  return null;
}

function Section({ title, items }: { title: string; items: Row[] | undefined }) {
  if (!items?.length) return null;
  return (
    <div className="mt-3 first:mt-0">
      <div className="mb-1 text-[12px] font-medium text-[var(--muted)]">{title}</div>
      <ul>
        {items.map((n) => {
          const { icon: Icon } = styleOf(n.kind);
          const note = extra(n);
          return (
            <li key={n.id}>
              <Link href={rowHref(n)} className="flex items-center gap-2 py-1 text-[13px] hover:underline">
                <Icon className="size-3.5 shrink-0 text-[var(--muted)]" aria-hidden />
                <span className="min-w-0 flex-1 truncate">{n.name}</span>
                {note && <span className="shrink-0 text-[12px] text-[var(--muted)]">{note}</span>}
              </Link>
            </li>
          );
        })}
      </ul>
    </div>
  );
}

/** Compact "Knowledge graph" card for one table or asset: usage, lineage neighbours, joins, similar assets, glossary terms and readers. */
export default function RelatedAssets({ node }: { node: string }) {
  const [loaded, setLoaded] = useState<Loaded | null>(null);

  useEffect(() => {
    let live = true;
    api<Response>(`/api/graph/related?node=${encodeURIComponent(node)}&limit=6`)
      .then((data) => { if (live) setLoaded({ key: node, data }); })
      .catch(() => { if (live) setLoaded({ key: node, data: null }); });
    return () => { live = false; };
  }, [node]);

  const done = loaded && loaded.key === node ? loaded.data : undefined;
  if (done === null || (done && !done.node)) return null;
  const r = (done?.related ?? {}) as Partial<Related>;

  return (
    <section aria-label="Knowledge graph" className="rounded-xl border border-[var(--divider)] p-3">
      <h4 className="mb-2 flex items-center gap-1.5 text-[13px] font-semibold leading-5"><Network className="size-3.5 text-[var(--muted)]" aria-hidden />Knowledge graph</h4>
      {!done || !done.node ? <SkeletonText lines={3} /> : (
        <>
          <Section title="Used by" items={r.used_by} />
          <Section title="Built from" items={r.built_from} />
          <Section title="Feeds" items={r.feeds} />
          <Section title="Often joined with" items={r.joined_with} />
          <Section title="Similar" items={r.similar} />
          <Section title="Glossary terms" items={r.terms} />
          <Section title="Most frequent readers" items={r.readers} />
          <Link href={`/graph?node=${encodeURIComponent(done.node.id)}`} className="mt-3 inline-block text-[13px] text-[var(--link)] hover:underline">Open in graph</Link>
        </>
      )}
    </section>
  );
}
