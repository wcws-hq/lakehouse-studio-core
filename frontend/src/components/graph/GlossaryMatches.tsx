// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { BookOpen } from "lucide-react";
import Link from "next/link";
import { useEffect, useState } from "react";
import { api } from "@/app/lib";
import { Badge } from "@/components/shell";
import type { TermMatch } from "./types";

type Loaded = { q: string; items: TermMatch[] };

/** Glossary terms matching the free-text part of a Discover search. Renders nothing when there is no match. */
export default function GlossaryMatches({ q }: { q: string }) {
  const [loaded, setLoaded] = useState<Loaded | null>(null);
  const text = q.trim();
  const eligible = text.replace(/\s/g, "").length >= 2 && !text.includes(":");

  useEffect(() => {
    if (!eligible) return;
    let live = true;
    const t = setTimeout(() => {
      api<{ items: TermMatch[] }>(`/api/graph/glossary/lookup?q=${encodeURIComponent(text)}&limit=3`)
        .then((r) => { if (live) setLoaded({ q: text, items: r.items }); })
        .catch(() => { if (live) setLoaded({ q: text, items: [] }); });
    }, 300);
    return () => { live = false; clearTimeout(t); };
  }, [text, eligible]);

  if (!eligible || !loaded || loaded.q !== text || loaded.items.length === 0) return null;

  return (
    <section aria-label="Glossary" className="mb-4 rounded-xl border border-[var(--divider)] p-3">
      <h4 className="mb-2 flex items-center gap-1.5 text-[13px] font-semibold leading-5"><BookOpen className="size-3.5 text-[var(--muted)]" aria-hidden />Glossary</h4>
      <ul className="flex flex-col divide-y divide-[var(--divider)]">
        {loaded.items.map((t) => (
          <li key={t.id} className="py-2 first:pt-0 last:pb-0">
            <div className="flex items-center gap-2">
              <span className="text-[13px] font-semibold">{t.name}</span>
              <Badge tone={t.status === "approved" ? "ok" : "neutral"}>{t.status}</Badge>
              <Link href={`/graph?tab=glossary&term=${encodeURIComponent(t.id)}`} className="ml-auto text-[13px] text-[var(--link)] hover:underline">View term</Link>
            </div>
            {t.definition && <p className="line-clamp-2 text-[12px] leading-4 text-[var(--muted)]">{t.definition}</p>}
            {t.synonyms.length > 0 && <p className="mt-1 text-[12px] text-[var(--muted)]">Also known as {t.synonyms.join(", ")}</p>}
            {t.assets.length > 0 && (
              <div className="mt-1 flex flex-wrap gap-x-3 gap-y-1 text-[12px]">
                {t.assets.slice(0, 5).map((a) => <Link key={a.id} href={`/graph?node=${encodeURIComponent(a.id)}`} className="hover:underline">{a.name}</Link>)}
              </div>
            )}
          </li>
        ))}
      </ul>
    </section>
  );
}
