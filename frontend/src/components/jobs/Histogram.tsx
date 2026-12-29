// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useRef, useState } from "react";
import { startOf, type Run } from "./types";

type Category = "failed" | "skipped" | "success" | "cancelled" | "running";

/** Stack order, bottom to top. */
const STACK: Category[] = ["success", "skipped", "cancelled", "running", "failed"];

const META: Record<Category, { label: string; color: string }> = {
  success: { label: "Succeeded", color: "var(--ok)" },
  skipped: { label: "Skipped", color: "var(--faint)" },
  cancelled: { label: "Canceled", color: "var(--muted)" },
  running: { label: "Running", color: "var(--accent)" },
  failed: { label: "Failed", color: "var(--err)" },
};

/** Legend order; the first three always show, the rest only when the runs contain them. */
const LEGEND: Category[] = ["failed", "skipped", "success", "cancelled", "running"];
const ALWAYS: Category[] = ["failed", "skipped", "success"];

const MIN = 60_000;
const DAY = 24 * 60 * MIN;
const BUCKET_WIDTHS = [MIN, 5 * MIN, 10 * MIN, 15 * MIN, 30 * MIN, 60 * MIN, 2 * 60 * MIN, 3 * 60 * MIN, 6 * 60 * MIN, 12 * 60 * MIN, DAY, 2 * DAY, 7 * DAY];
const MAX_BUCKETS = 48;
const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

const H = 146;
const M = { left: 24, right: 16, top: 16, bottom: 23 };

function niceTicks(max: number): number[] {
  if (max <= 4) return Array.from({ length: max + 1 }, (_, i) => i);
  const raw = max / 4;
  const mag = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 5, 10].map((m) => m * mag).find((s) => s >= raw) as number;
  return Array.from({ length: Math.ceil(max / step) + 1 }, (_, i) => i * step);
}

/** "13 Oct, 12 AM" (hour shown when buckets are shorter than a day). */
function axisLabel(ms: number, bucket: number) {
  const d = new Date(ms);
  const day = `${d.getDate()} ${MONTHS[d.getMonth()]}`;
  if (bucket >= DAY) return day;
  const h = d.getHours();
  return `${day}, ${h % 12 || 12} ${h < 12 ? "AM" : "PM"}`;
}

function Swatch({ category }: { category: Category }) {
  const c = META[category].color;
  const style = category === "failed"
    ? { background: `repeating-linear-gradient(135deg, ${c} 0 2px, transparent 2px 4px)`, border: `1px solid ${c}` }
    : { background: c };
  return <span className="inline-block size-3 shrink-0 rounded-[3px]" style={style} />;
}

/** Runs per time bucket, stacked by outcome. */
export function Histogram({ runs, from, to }: { runs: Run[]; from: number; to: number }) {
  const box = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(1000);
  useEffect(() => {
    const el = box.current;
    if (!el) return;
    const ro = new ResizeObserver(([entry]) => setWidth(Math.max(320, Math.round(entry.contentRect.width))));
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  const span = Math.max(to - from, MIN);
  const bucket = BUCKET_WIDTHS.find((w) => span / w <= MAX_BUCKETS) ?? BUCKET_WIDTHS[BUCKET_WIDTHS.length - 1];
  const first = Math.floor(from / bucket) * bucket;
  const n = Math.max(1, Math.ceil((from + span - first) / bucket));
  const buckets = Array.from({ length: n }, () => ({ success: 0, skipped: 0, cancelled: 0, running: 0, failed: 0 }));
  const present: Record<string, true> = {};
  for (const r of runs) {
    const idx = Math.floor((startOf(r) - first) / bucket);
    const cat = (r.status === "pending" ? "running" : r.status) as Category;
    if (idx >= 0 && idx < n) { buckets[idx][cat]++; present[cat] = true; } // pending counts as running
  }
  const totals = buckets.map((b) => STACK.reduce((sum, c) => sum + b[c], 0));
  const ticks = niceTicks(Math.max(1, ...totals));
  const yMax = ticks[ticks.length - 1];
  const plotW = width - M.left - M.right;
  const plotH = H - M.top - M.bottom;
  const slot = plotW / n;
  const y = (v: number) => M.top + plotH - (v / yMax) * plotH;
  const labelEvery = Math.max(1, Math.ceil(n / Math.max(2, Math.floor(plotW / 150))));
  const legend = LEGEND.filter((c) => ALWAYS.includes(c) || present[c]);

  return (
    <div ref={box}>
      <svg width={width} height={H} role="img" aria-label="Runs over time" className="block">
        <defs>
          <pattern id="runs-hatch" width="4" height="4" patternUnits="userSpaceOnUse" patternTransform="rotate(45)">
            <rect width="4" height="4" style={{ fill: "var(--err-bg)" }} />
            <rect width="2" height="4" style={{ fill: "var(--err)" }} />
          </pattern>
        </defs>
        {ticks.map((t) => (
          <g key={t}>
            <line x1={M.left} x2={width - M.right} y1={y(t)} y2={y(t)} strokeWidth="1" style={{ stroke: t === 0 ? "var(--line-strong)" : "var(--divider)" }} />
            <text x={M.left - 8} y={y(t) + 4} textAnchor="end" fontSize="11" style={{ fill: "var(--muted)" }}>{t}</text>
          </g>
        ))}
        {buckets.map((b, i) => {
          const x = M.left + i * slot;
          const barW = Math.max(2, slot * 0.7);
          let acc = 0;
          const detail = STACK.filter((c) => b[c] > 0).map((c) => `${META[c].label}: ${b[c]}`).join(", ");
          return (
            <g key={i}>
              <title>{`${axisLabel(first + i * bucket, bucket)}\n${totals[i] === 0 ? "No runs" : `${totals[i]} ${totals[i] === 1 ? "run" : "runs"} (${detail})`}`}</title>
              <rect x={x} y={M.top} width={slot} height={plotH} fill="transparent" />
              {STACK.map((c) => {
                if (b[c] === 0) return null;
                const top = y(acc + b[c]);
                const h = y(acc) - top;
                acc += b[c];
                return <rect key={c} x={x + (slot - barW) / 2} y={top} width={barW} height={h} rx={Math.min(2, barW / 2)} style={{ fill: c === "failed" ? "url(#runs-hatch)" : META[c].color }} />;
              })}
            </g>
          );
        })}
        {buckets.map((_, i) => {
          if (i % labelEvery !== 0) return null;
          const x = M.left + i * slot + slot / 2;
          if (x < M.left + 40 || x > width - M.right - 40) return null;
          return (
            <g key={i}>
              <line x1={x} x2={x} y1={M.top + plotH} y2={M.top + plotH + 4} style={{ stroke: "var(--muted)" }} />
              <text x={x} y={H - 6} textAnchor="middle" fontSize="11" style={{ fill: "var(--muted)" }}>{axisLabel(first + i * bucket, bucket)}</text>
            </g>
          );
        })}
      </svg>
      <div className="flex flex-wrap items-center gap-5 pb-2.5 pl-7 text-[11px] text-[var(--muted)]">
        {legend.map((c) => (
          <span key={c} className="inline-flex items-center gap-2"><Swatch category={c} />{META[c].label}</span>
        ))}
      </div>
    </div>
  );
}
