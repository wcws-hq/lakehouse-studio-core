// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { ArrowDown, PanelRightClose } from "lucide-react";
import { Fragment, type ReactNode } from "react";
import { Badge, IconButton, Spinner, cx, hueColor } from "@/components/shell";
import { SEVERITY_LABEL, styleOf } from "./kinds";
import type { GraphNode, Impact, PathResult, Severity } from "./types";

const ORDER: Severity[] = ["breaks", "may_break", "cascades", "unverified"];
const TONE: Record<Severity, "err" | "warn" | "neutral" | "info"> = { breaks: "err", may_break: "warn", cascades: "warn", unverified: "neutral" };

function Shell({ title, onClose, children }: { title: string; onClose: () => void; children: ReactNode }) {
  return (
    <aside aria-label={title} className="flex h-full w-[380px] shrink-0 flex-col overflow-hidden border-l border-[var(--divider)] bg-[var(--bg)]">
      <div className="flex items-center gap-2 px-4 py-3">
        <h2 className="min-w-0 flex-1 truncate text-[15px] font-semibold">{title}</h2>
        <IconButton label="Close panel" size="sm" icon={<PanelRightClose />} onClick={onClose} />
      </div>
      <div className="min-h-0 flex-1 overflow-auto">{children}</div>
    </aside>
  );
}

function Row({ n, onSelect, note }: { n: GraphNode; onSelect: (id: string) => void; note?: string }) {
  const { icon: Icon, hue } = styleOf(n.kind);
  return (
    <button type="button" onClick={() => onSelect(n.id)} className="flex w-full cursor-pointer items-start gap-2 rounded px-1 py-1.5 text-left hover:bg-[var(--hover)]">
      <Icon size={15} className="mt-0.5 shrink-0" style={{ color: hueColor(hue) }} />
      <span className="min-w-0 flex-1"><span className="block truncate text-[var(--link)]">{n.name}</span><span className="block text-[11px] leading-4 text-[var(--muted)]">{n.kind_label}{note ? ` · ${note}` : ""}</span></span>
    </button>
  );
}

/** Blast radius of dropping or changing the chosen asset or column, grouped by how sure the graph is that it breaks. */
export function ImpactPanel({ impact, loading, onSelect, onClose }: { impact: Impact | null; loading: boolean; onSelect: (id: string) => void; onClose: () => void }) {
  const label = impact ? `${impact.change === "drop" ? "Dropping" : impact.change === "rename" ? "Renaming" : "Changing the type of"} ${impact.column ? `${impact.column} in ` : ""}${impact.target.name}` : "Impact analysis";
  return (
    <Shell title={label} onClose={onClose}>
      {loading && <div className="flex items-center gap-2 px-4 py-3 text-[var(--muted)]"><Spinner />Working out the blast radius</div>}
      {!loading && !impact && <p className="px-4 py-3 text-[var(--muted)]">Pick an asset in the search box, then choose a column and a change to simulate. Everything that depends on it is highlighted.</p>}
      {impact && !loading && (
        <div className="px-4 pb-4">
          <div className="flex flex-wrap gap-1.5 pb-3">
            <Badge tone={impact.summary.total ? "err" : "ok"}>{impact.summary.total} affected</Badge>
            {ORDER.filter((s) => impact.summary.by_severity[s]).map((s) => <Badge key={s} tone={TONE[s]}>{impact.summary.by_severity[s]} {SEVERITY_LABEL[s].toLowerCase()}</Badge>)}
          </div>
          {impact.summary.total === 0 && <p className="text-[var(--muted)]">Nothing in the graph depends on this, so changing it should not break anything the graph knows about.</p>}
          {impact.columns && impact.columns.length > 1 && <p className="pb-2 text-[12px] text-[var(--muted)]">Derived columns: {impact.columns.filter((c) => !c.endsWith(`.${impact.column}`)).join(", ")}</p>}
          {ORDER.map((s) => {
            const list = impact.affected.filter((a) => a.severity === s && a.node.kind !== "column");
            if (!list.length) return null;
            return (
              <section key={s} className="mb-3">
                <h3 className="pb-1 text-[12px] font-semibold text-[var(--muted)]">{SEVERITY_LABEL[s]} ({list.length})</h3>
                {list.map((a) => <Row key={a.node.id} n={a.node} onSelect={onSelect} note={a.reason} />)}
              </section>
            );
          })}
          {impact.summary.by_severity.unverified ? <p className="text-[12px] text-[var(--muted)]">Unverified: column lineage could not confirm whether these tables use the column. Check their SQL.</p> : null}
        </div>
      )}
    </Shell>
  );
}

/** The paths found between two assets: pick one to highlight it on the canvas. */
export function PathPanel({ paths, loading, index, onIndex, onSelect, onClose }: { paths: PathResult | null; loading: boolean; index: number; onIndex: (i: number) => void; onSelect: (id: string) => void; onClose: () => void }) {
  return (
    <Shell title="Path between assets" onClose={onClose}>
      {loading && <div className="flex items-center gap-2 px-4 py-3 text-[var(--muted)]"><Spinner />Looking for a connection</div>}
      {!loading && !paths && <p className="px-4 py-3 text-[var(--muted)]">Pick the asset to start from, then the one to reach, for example a raw table and a dashboard.</p>}
      {paths && !loading && paths.paths.length === 0 && <p className="px-4 py-3 text-[var(--muted)]">These assets are not connected in the graph you can see.</p>}
      {paths && !loading && paths.paths.map((p, i) => (
        <section key={i} className={cx("mx-3 mb-3 rounded border px-3 py-2", i === index ? "border-[var(--accent)] bg-[var(--accent-bg)]" : "border-[var(--divider)]")}>
          <button type="button" onClick={() => onIndex(i)} aria-pressed={i === index} className="mb-1 flex w-full cursor-pointer items-center justify-between text-left font-medium">
            <span>Path {i + 1}</span>
            <span className="text-[12px] font-normal text-[var(--muted)]">{p.length} step{p.length === 1 ? "" : "s"} · {p.mode === "lineage" ? "data flow" : "relationships"}</span>
          </button>
          {p.direction && <p className="pb-1 text-[11px] text-[var(--muted)]">Data {p.direction}</p>}
          {p.nodes.map((n, j) => (
            <Fragment key={n.id}>
              <Row n={n} onSelect={onSelect} />
              {j < p.edges.length && <div className="ml-1 flex items-center gap-1 pb-0.5 text-[11px] text-[var(--muted)]"><ArrowDown size={12} />{p.edges[j].label}</div>}
            </Fragment>
          ))}
        </section>
      ))}
    </Shell>
  );
}
