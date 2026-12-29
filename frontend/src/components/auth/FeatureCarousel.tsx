// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useState, type ComponentType } from "react";
import { Database, ShieldCheck, Sparkles, SquareTerminal, Workflow } from "lucide-react";
import { AI_NAME } from "@/lib/brand";
import { useReducedMotion } from "./useReducedMotion";

const ROTATE_MS = 6000;

type Highlight = { icon: ComponentType<{ size?: number; "aria-hidden"?: boolean }>; title: string; body: string };

const HIGHLIGHTS: Highlight[] = [
  { icon: SquareTerminal, title: "SQL editor", body: "Write and run queries with history, charts and results you can share with your team." },
  { icon: Database, title: "Catalog and lineage", body: "Browse every table, see where its data comes from and who is allowed to use it." },
  { icon: Workflow, title: "Jobs and pipelines", body: "Schedule notebooks, SQL and dbt models, and get alerted when a run needs attention." },
  { icon: Sparkles, title: `${AI_NAME} assistant`, body: "Ask about your data in plain language and get answers you can check against the source." },
  { icon: ShieldCheck, title: "Governance built in", body: "Roles, groups and an audit log decide who can see and change what." },
];

/**
 * Rotating product highlights for the brand panel. Rotates every 6 seconds, stops while the pointer or keyboard focus is inside,
 * and does not rotate at all when the user prefers reduced motion (the dots still switch it by hand). Not a live region: it never interrupts a screen reader.
 */
export function FeatureCarousel() {
  const reduced = useReducedMotion();
  const [index, setIndex] = useState(0);
  const [held, setHeld] = useState(0); // number of reasons to hold still: pointer inside, focus inside
  const paused = held > 0;
  const rotating = !reduced && !paused;

  useEffect(() => {
    if (!rotating) return;
    const timer = window.setTimeout(() => setIndex((i) => (i + 1) % HIGHLIGHTS.length), ROTATE_MS);
    return () => window.clearTimeout(timer);
  }, [index, rotating]);

  return (
    <section aria-roledescription="carousel" aria-label="Product highlights" aria-live="off"
      onPointerEnter={() => setHeld((n) => n + 1)} onPointerLeave={() => setHeld((n) => Math.max(0, n - 1))}
      onFocus={() => setHeld((n) => n + 1)} onBlur={() => setHeld((n) => Math.max(0, n - 1))}>
      <div className="grid">
        {HIGHLIGHTS.map((h, i) => {
          const Icon = h.icon;
          return (
            <div key={h.title} role="group" aria-roledescription="slide" aria-label={`${i + 1} of ${HIGHLIGHTS.length}`} aria-hidden={i !== index} data-active={i === index}
              className="ls-auth-highlight flex gap-4 [grid-area:1/1]">
              <span className="grid size-10 shrink-0 place-items-center rounded-xl border border-[var(--line-strong)] bg-[color-mix(in_srgb,var(--ls-auth-c1)_14%,transparent)] text-[var(--text)]">
                <Icon size={18} aria-hidden />
              </span>
              <div className="min-w-0">
                <h3 className="text-[15px] font-semibold leading-6 tracking-[-0.01em]">{h.title}</h3>
                <p className="mt-0.5 max-w-[420px] text-[13px] leading-5 text-[var(--muted)]">{h.body}</p>
              </div>
            </div>
          );
        })}
      </div>
      <div className="mt-5 flex items-center">
        {HIGHLIGHTS.map((h, i) => {
          const active = i === index;
          return (
            <button key={h.title} type="button" aria-label={`Show highlight ${i + 1} of ${HIGHLIGHTS.length}: ${h.title}`} aria-current={active} onClick={() => setIndex(i)}
              className="flex h-6 cursor-pointer items-center rounded-full px-1">
              <span className="ls-auth-dot" data-active={active}>
                {active && <span key={`${index}-${rotating}`} className="ls-auth-dot-fill" data-run={rotating} />}
              </span>
            </button>
          );
        })}
      </div>
    </section>
  );
}
