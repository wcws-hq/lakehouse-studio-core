// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { Database, Play, Search, ShieldCheck, Table2 } from "lucide-react";
import { VyxMark } from "@/components/auth/BrandMark";

/*
 * Stylized drawings of three screens, built from the theme tokens. They are illustrations, not screenshots: the names are examples, and wherever a real screen
 * shows data the drawing shows grey bars instead of numbers. All of them are aria-hidden; the text next to each one says what the feature does.
 */

function Illustration() {
  return <span className="rounded-full border border-[var(--line)] px-2 py-0.5 text-[11px] leading-4 text-[var(--faint)]">Illustration</span>;
}

function WindowBar({ title }: { title: string }) {
  return (
    <div className="flex items-center gap-3 border-b border-[var(--divider)] bg-[var(--surface-2)] px-4 py-2.5">
      <span className="flex gap-1.5"><i className="size-2.5 rounded-full bg-[var(--surface-4)]" /><i className="size-2.5 rounded-full bg-[var(--surface-4)]" /><i className="size-2.5 rounded-full bg-[var(--surface-4)]" /></span>
      <span className="truncate text-[12px] text-[var(--muted)]">{title}</span>
      <span className="ml-auto"><Illustration /></span>
    </div>
  );
}

const LINES: readonly (readonly [string, string][])[] = [
  [["fw-c", "-- Orders by region, last 90 days"]],
  [["fw-k", "SELECT"], ["", " region,"]],
  [["", "       "], ["fw-f", "count"], ["", "(*) "], ["fw-k", "AS"], ["", " orders,"]],
  [["", "       "], ["fw-f", "sum"], ["", "(total) "], ["fw-k", "AS"], ["", " revenue"]],
  [["fw-k", "FROM"], ["", " sales.orders"]],
  [["fw-k", "WHERE"], ["", " ordered_at >= "], ["fw-f", "current_date"], ["", " - 90"]],
  [["fw-k", "GROUP BY"], ["", " region"]],
  [["fw-k", "ORDER BY"], ["", " revenue "], ["fw-k", "DESC"], ["", ";"]],
];

const TREE = ["sales", "orders", "customers", "regions"] as const;

/** A SQL editor: file tree, query with highlighted keywords, a run button and a results grid drawn as bars. */
export function SqlMock() {
  return (
    <div aria-hidden className="fw-win select-none text-[var(--text)]">
      <WindowBar title="Lakehouse Studio, SQL editor" />
      <div className="flex items-center gap-2 border-b border-[var(--divider)] px-4 py-2">
        <span className="rounded-md border border-[var(--line)] bg-[var(--surface-3)] px-2.5 py-1 text-[12px]">orders_by_region.sql</span>
        <span className="hidden items-center gap-1.5 rounded-md border border-[var(--line)] px-2 py-1 text-[12px] text-[var(--muted)] sm:inline-flex"><Database size={12} strokeWidth={1.5} />DuckDB</span>
        <span className="ls-primary ml-auto inline-flex items-center gap-1.5 rounded-md px-2.5 py-1 text-[12px] font-medium"><Play size={11} strokeWidth={2} fill="currentColor" />Run</span>
      </div>
      <div className="grid sm:grid-cols-[132px_1fr]">
        <div className="hidden border-r border-[var(--divider)] bg-[var(--surface-1)] p-3 sm:block">
          <div className="mb-2 flex items-center gap-1.5 text-[11px] uppercase tracking-[0.12em] text-[var(--faint)]"><Search size={11} strokeWidth={1.5} />Catalog</div>
          <ul className="space-y-1.5 text-[12px] text-[var(--muted)]">
            {TREE.map((t, i) => (
              <li key={t} className={`flex items-center gap-1.5 ${i === 0 ? "text-[var(--text)]" : "pl-3"}`}><Table2 size={12} strokeWidth={1.5} className={i === 0 ? "text-[var(--accent-text)]" : ""} />{t}</li>
            ))}
          </ul>
        </div>
        <div className="min-w-0">
          <div className="fw-code overflow-hidden px-4 py-3">
            {LINES.map((line, i) => (
              <div key={i} className="flex gap-4"><span className="w-3 shrink-0 text-right text-[var(--faint)]">{i + 1}</span><span className="whitespace-pre">{line.map(([cls, text], j) => <span key={j} className={cls}>{text}</span>)}</span></div>
            ))}
          </div>
          <div className="border-t border-[var(--divider)] bg-[var(--surface-1)] px-4 py-3">
            <div className="grid grid-cols-[1.2fr_1fr_1fr] gap-4 pb-2 text-[11px] uppercase tracking-[0.12em] text-[var(--faint)]"><span>region</span><span>orders</span><span>revenue</span></div>
            {[78, 64, 70, 52].map((w, i) => (
              <div key={i} className="grid grid-cols-[1.2fr_1fr_1fr] items-center gap-4 border-t border-[var(--divider)] py-2.5">
                <span className="fw-skel" style={{ width: `${w}%` }} /><span className="fw-skel" style={{ width: `${w - 24}%` }} /><span className="fw-skel" style={{ width: `${w - 12}%` }} />
              </div>
            ))}
          </div>
        </div>
      </div>
    </div>
  );
}

/** The card Vyx shows before it runs a query: the statement, a read-only badge and the choices. */
export function VyxPermissionCard() {
  return (
    <div aria-hidden className="select-none rounded-2xl border border-[var(--line-strong)] bg-[var(--pop)] p-3.5 shadow-[var(--shadow-menu)] backdrop-blur-xl">
      <div className="flex items-center gap-2 text-[13px] font-semibold text-[var(--text)]"><ShieldCheck size={15} strokeWidth={1.75} className="text-[var(--accent-text)]" />Vyx wants to run this query</div>
      <div className="mt-2.5 rounded-lg border border-[var(--divider)] bg-[var(--surface-1)] p-2.5">
        <div className="mb-1.5 flex items-center gap-2 text-[11px] text-[var(--muted)]"><span className="rounded-full bg-[var(--tag-bg)] px-1.5 py-0.5">select</span>Read only</div>
        <div className="fw-code text-[11px]"><span className="fw-k">SELECT</span> region, <span className="fw-f">count</span>(*) <span className="fw-k">FROM</span> sales.orders</div>
      </div>
      <div className="mt-3 flex flex-wrap gap-2 text-[12px]">
        <span className="ls-primary rounded-md px-2.5 py-1.5 font-medium">Allow once</span>
        <span className="rounded-md border border-[var(--line-strong)] px-2.5 py-1.5 text-[var(--muted)]">No, I&apos;ll run it myself</span>
      </div>
    </div>
  );
}

type NodeSpec = { id: string; x: number; y: number; label: string; kind: "source" | "model" | "dash" };
const NODES: readonly NodeSpec[] = [
  { id: "raw_orders", x: 18, y: 38, label: "raw.orders", kind: "source" },
  { id: "raw_customers", x: 18, y: 142, label: "raw.customers", kind: "source" },
  { id: "raw_regions", x: 18, y: 246, label: "raw.regions", kind: "source" },
  { id: "stg_orders", x: 214, y: 38, label: "stg_orders", kind: "model" },
  { id: "stg_customers", x: 214, y: 142, label: "stg_customers", kind: "model" },
  { id: "fct_sales", x: 410, y: 90, label: "fct_sales", kind: "model" },
  { id: "dash", x: 410, y: 214, label: "Sales dashboard", kind: "dash" },
];
const EDGES: readonly (readonly [string, string, boolean])[] = [
  ["raw_orders", "stg_orders", true], ["raw_customers", "stg_customers", false], ["raw_regions", "stg_customers", false],
  ["stg_orders", "fct_sales", true], ["stg_customers", "fct_sales", false], ["fct_sales", "dash", true],
];
const W = 150;
const H = 44;
const KIND_COLOR = { source: "var(--accent-3)", model: "var(--accent)", dash: "var(--accent-2)" } as const;
const KIND_LABEL = { source: "Source", model: "dbt model", dash: "Dashboard" } as const;

/** A lineage graph: sources feed dbt models, which feed a dashboard. One path is lit, the way the real page highlights what you selected. */
export function LineageMock() {
  const at = (id: string) => NODES.find((n) => n.id === id)!;
  return (
    <div aria-hidden className="fw-win select-none">
      <WindowBar title="Lakehouse Studio, Lineage" />
      <div className="flex flex-wrap items-center gap-x-4 gap-y-1 border-b border-[var(--divider)] px-4 py-2 text-[12px] text-[var(--muted)]">
        {(Object.keys(KIND_LABEL) as (keyof typeof KIND_LABEL)[]).map((k) => (
          <span key={k} className="inline-flex items-center gap-1.5"><i className="size-2 rounded-full" style={{ background: KIND_COLOR[k] }} />{KIND_LABEL[k]}</span>
        ))}
      </div>
      <svg viewBox="0 0 578 308" className="block h-auto w-full bg-[var(--surface-1)]" fill="none">
        <defs>
          <pattern id="fw-lin-dots" width="22" height="22" patternUnits="userSpaceOnUse"><circle cx="1" cy="1" r="1" fill="var(--divider)" /></pattern>
        </defs>
        <rect width="578" height="308" fill="url(#fw-lin-dots)" />
        {EDGES.map(([a, b, lit]) => {
          const from = at(a);
          const to = at(b);
          const x1 = from.x + W;
          const y1 = from.y + H / 2;
          const x2 = to.x;
          const y2 = to.y + H / 2;
          const mid = (x1 + x2) / 2;
          return <path key={`${a}-${b}`} d={`M${x1} ${y1} C${mid} ${y1} ${mid} ${y2} ${x2} ${y2}`} stroke={lit ? "var(--accent)" : "var(--border)"} strokeWidth={lit ? 1.75 : 1.25} className={lit ? "fw-edge" : undefined} />;
        })}
        {NODES.map((n) => (
          <g key={n.id} transform={`translate(${n.x} ${n.y})`}>
            <rect width={W} height={H} rx="10" fill="var(--panel)" stroke="var(--line-strong)" />
            <rect x="0" y="0" width="4" height={H} rx="2" fill={KIND_COLOR[n.kind]} />
            <text x="18" y="27" fill="var(--text)" fontSize="13" fontFamily="var(--font-mono)">{n.label}</text>
          </g>
        ))}
      </svg>
    </div>
  );
}

/** A Vyx chat: a question, the answer with its query and the permission step. */
export function VyxMock() {
  return (
    <div aria-hidden className="fw-win select-none">
      <WindowBar title="Lakehouse Studio, Vyx" />
      <div className="space-y-4 bg-[var(--surface-1)] p-4 sm:p-5">
        <div className="ml-auto w-fit max-w-[88%] rounded-2xl rounded-br-md border border-[var(--line)] bg-[var(--surface-3)] px-3.5 py-2.5 text-[13px] text-[var(--text)]">Which regions ordered the most in the last 90 days?</div>
        <div className="flex items-start gap-3">
          <VyxMark size={26} className="mt-0.5 shrink-0" />
          <div className="min-w-0 flex-1 space-y-3 text-[13px] text-[var(--muted)]">
            <p>I will group the orders by region and sort them. The query runs as you, so your row filters and column masks apply.</p>
            <VyxPermissionCard />
            <div className="flex items-center gap-2 text-[12px] text-[var(--faint)]"><span className="fw-dot-live size-1.5 rounded-full bg-[var(--accent-4)]" />Waiting for your permission<span className="fw-caret" /></div>
          </div>
        </div>
      </div>
    </div>
  );
}
