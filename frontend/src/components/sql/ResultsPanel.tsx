// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { ChevronDown, CircleCheck, Columns3, Gauge, History, Maximize2, Minimize2, Network, PanelRight, Plus, Rows3, Table2, Timer, TriangleAlert, Wrench, X } from "lucide-react";
import { AI_NAME } from "@/lib/brand";
import { VyxIcon } from "@/components/ai/vyx/VyxIcon";
import { Badge, Button, EmptyState, IconButton, IconTile, Menu, Skeleton, Spinner, cx, hueColor, type MenuEntry } from "@/components/shell";
import { ExportMenu, readsRows, type FullSource } from "@/components/export";
import { ColumnGlyph, DataGrid, plainText, rowCountLabel, type GridCounts, type GridHandle } from "@/components/grid";
import VizChart from "./viz/VizChart";
import { VIZ_LOOK } from "./viz/vizLook";
import { aiSummary, formatDuration } from "./format";
import type { ExecResult, RunState, Viz } from "./types";
import { LearnMore } from "@/components/help/LearnMore";

const TAB = "relative -mb-px inline-flex h-9 shrink-0 cursor-pointer items-center gap-1.5 whitespace-nowrap px-2.5 text-[13px] font-medium after:absolute after:inset-x-2 after:bottom-0 after:h-0.5 after:rounded-full after:transition-opacity";
const TAB_ON = "text-[var(--text)] after:bg-[image:var(--grad-primary)] after:opacity-100 after:shadow-[0_0_10px_var(--accent)]";
const TAB_OFF = "text-[var(--muted)] after:bg-[var(--muted)] after:opacity-0 hover:text-[var(--text)] hover:after:opacity-40";

/** "Ran just now", "Ran 5m ago": the age of the last run, with the exact time in the tooltip. */
function ranLabel(at: number, now: number): { text: string; title: string } {
  const s = Math.max(0, Math.round((now - at) / 1000));
  const age = s < 30 ? "just now" : s < 3600 ? `${Math.max(1, Math.round(s / 60))}m ago` : s < 86400 ? `${Math.round(s / 3600)}h ago` : `${Math.round(s / 86400)}d ago`;
  return { text: `Ran ${age}`, title: new Date(at).toLocaleString() };
}

function Placeholder({ art, title, hint, action }: { art: "data" | "chart"; title: string; hint: string; action?: ReactNode }) {
  return (
    <div className="grid h-full place-items-center overflow-auto px-4">
      <EmptyState compact art={art} title={title} description={hint} action={action} />
    </div>
  );
}

/** Table-shaped shimmer under the running message, so the panel keeps its shape while the engine works. */
function Running({ startedAt }: { startedAt: number }) {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const t = setInterval(() => setNow(Date.now()), 100);
    return () => clearInterval(t);
  }, []);
  return (
    <div role="status" aria-label="Running query" className="h-full overflow-hidden">
      <div className="flex h-10 items-center gap-2 border-b border-[var(--divider)] bg-[var(--surface-1)] px-3 text-[var(--muted)]">
        <Spinner size={16} className="text-[var(--accent)]" />
        <span className="font-medium text-[var(--text)]">Running query</span>
        <span className="tnum">{((now - startedAt) / 1000).toFixed(1)}s</span>
      </div>
      <div aria-hidden className="flex flex-col gap-3 px-3 py-4">
        {[0, 1, 2, 3, 4, 5].map((r) => (
          <div key={r} className="flex gap-4" style={{ opacity: 1 - r * 0.13 }}>
            {[12, 24, 16, 10, 20].map((w, c) => <Skeleton key={c} className="h-3.5" style={{ width: `${w}%` }} />)}
          </div>
        ))}
      </div>
    </div>
  );
}

type Props = {
  run: RunState | undefined;
  tabName: string;
  vizs: Viz[];
  view: string;
  onView: (v: string) => void;
  onAddViz: () => void;
  onEditViz: (id: string) => void;
  onDuplicateViz: (id: string) => void;
  onRenameViz: (id: string) => void;
  onDeleteViz: (id: string) => void;
  onClose: () => void;
  expanded: boolean;
  onToggleExpand: () => void;
  onOpenHistory: () => void;
  onOpenProfile: (statementId: string) => void;
  /** Open the assistant with this failed run: explain the error, or fix the SQL. */
  onDiagnose: () => void;
  onFixError: () => void;
  /** Open the query plan viewer for the selected or current statement. */
  onExplain: () => void;
};

/** Output area under the editor: result and visualization tabs, table tools, and the download/runtime footer. */
export default function ResultsPanel(p: Props) {
  const [picked, setPicked] = useState(-1);
  const [detailsOpen, setDetailsOpen] = useState(false);
  const [now, setNow] = useState(() => Date.now());
  const [counts, setCounts] = useState<GridCounts | null>(null);
  const grid = useRef<GridHandle>(null);

  useEffect(() => {
    const t = setInterval(() => setNow(Date.now()), 20_000);
    return () => clearInterval(t);
  }, []);

  const outcomes = p.run?.status === "done" ? p.run.outcomes : [];
  const tables = outcomes.map((o, i) => ({ o, i }));
  const resultIdx = (() => {
    if (picked >= 0 && picked < outcomes.length) return picked;
    for (let i = outcomes.length - 1; i >= 0; i--) {
      const o = outcomes[i];
      if (o.ok && o.result.columns.length > 0) return i;
    }
    return Math.max(0, outcomes.length - 1);
  })();
  const current = outcomes[resultIdx];
  const result: ExecResult | null = current?.ok && current.result.columns.length > 0 ? current.result : null;
  // a new run resets view-only tools
  const runKey = p.run?.status === "done" ? outcomes.map((o) => (o.ok ? o.result.statement_id : o.finishedAt)).join("|") : "";
  const [seenKey, setSeenKey] = useState(runKey);
  if (seenKey !== runKey) {
    setSeenKey(runKey);
    setPicked(-1);
  }

  const viz = p.vizs.find((v) => v.id === p.view);
  const onTable = !viz;
  const toolbar = onTable && result;

  /** What the table shows right now (filters, sort and hidden columns applied); the raw result while a chart is open. */
  function shownRows() {
    return grid.current?.view() ?? result;
  }

  /** Lets Download full result run the statement of this tab again, on the compute and with the parameter values it ran with. */
  const ran = current?.ok ? current.ran : undefined;
  const full: FullSource | null = current?.ok && ran && readsRows(current.statement)
    ? { statement: current.statement, engine: ran.engine, warehouseId: ran.warehouseId, schema: ran.schema, params: ran.params }
    : null;

  const vizMenu = (v: Viz): MenuEntry[] => [
    { label: "Edit visualization", onSelect: () => p.onEditViz(v.id), disabled: !result },
    { label: "Rename", onSelect: () => p.onRenameViz(v.id) },
    { label: "Duplicate", onSelect: () => p.onDuplicateViz(v.id) },
    { type: "separator" },
    { label: "Delete", danger: true, onSelect: () => p.onDeleteViz(v.id) },
  ];

  const showTabs = !!p.run || p.vizs.length > 0;
  const header = (
    <div className="flex h-9 shrink-0 items-center border-b border-[var(--divider)] bg-[var(--surface-1)] pl-1.5 pr-2">
      <div role="tablist" className="flex min-w-0 items-center overflow-x-auto overflow-y-hidden [scrollbar-width:none] [&>*]:shrink-0">
        {!showTabs && (
          <button role="tab" type="button" aria-selected className={cx(TAB, TAB_ON)}><Table2 size={14} style={{ color: hueColor("cyan") }} />Output</button>
        )}
        {showTabs && (tables.length > 1 ? tables : [{ o: current, i: 0 }]).map(({ o, i }) => {
          const empty = o?.ok && o.result.columns.length === 0;
          const failed = o && !o.ok;
          const label = tables.length > 1 ? (empty ? `Statement ${i + 1}` : failed ? `Error ${i + 1}` : `Table ${i + 1}`) : "Table";
          const active = onTable && (tables.length <= 1 || i === resultIdx);
          const Glyph = failed ? TriangleAlert : empty ? CircleCheck : Table2;
          const color = failed ? "rose" : empty ? "emerald" : "cyan";
          return (
            <button key={i} role="tab" type="button" aria-selected={active} onClick={() => { setPicked(i); p.onView("table"); }} className={cx(TAB, active ? TAB_ON : TAB_OFF)}>
              <Glyph size={14} style={{ color: hueColor(color) }} />{label}
            </button>
          );
        })}
        {p.vizs.map((v) => {
          const { icon: Glyph, hue } = VIZ_LOOK[v.type];
          return (
            <button key={v.id} role="tab" type="button" aria-selected={p.view === v.id} onClick={() => p.onView(v.id)} className={cx(TAB, p.view === v.id ? TAB_ON : TAB_OFF)}>
              <Glyph size={14} style={{ color: hueColor(hue) }} /><span className="max-w-[180px] truncate">{v.name}</span>
            </button>
          );
        })}
      </div>
      {viz && <Menu align="start" items={vizMenu(viz)} trigger={<IconButton label="Visualization options" icon={<ChevronDown />} size="sm" tooltip={false} />} />}
      {showTabs && <IconButton label="Add visualization" icon={<Plus />} size="sm" disabled={!result} onClick={p.onAddViz} className="ml-1" />}
      <div className="ml-auto flex shrink-0 items-center gap-1 pl-2">
        {toolbar && <IconButton label="Column details" icon={<PanelRight />} size="sm" active={detailsOpen} onClick={() => setDetailsOpen((o) => !o)} />}
        <Button size="sm" variant="ghost" icon={<Network />} onClick={p.onExplain}>Explain</Button>
        {result && <ExportMenu frame={shownRows} fileName={tables.length > 1 ? `${p.tabName}-table-${resultIdx + 1}` : p.tabName} full={full} subject={tables.length > 1 ? `Table ${resultIdx + 1}` : undefined} />}
        {p.run && <IconButton label="Execution history" icon={<History />} size="sm" onClick={p.onOpenHistory} />}
        <span aria-hidden className="mx-1 h-4 w-px bg-[var(--line-strong)]" />
        <IconButton label={p.expanded ? "Restore bottom panel" : "Expand bottom panel"} icon={p.expanded ? <Minimize2 /> : <Maximize2 />} size="sm" onClick={p.onToggleExpand} />
        <IconButton label="Close bottom panel" icon={<X />} size="sm" onClick={p.onClose} />
      </div>
    </div>
  );

  let body: ReactNode;
  if (!p.run) body = <Placeholder art="data" title="No results yet" hint="Run the query to see its rows, charts and timing here." action={<LearnMore doc="sql-editor" anchor="running-queries" />} />;
  else if (p.run.status === "running") body = <Running startedAt={p.run.startedAt} />;
  else if (current && !current.ok) {
    const title = current.cancelled ? "Query cancelled" : current.durationMs > 0 ? `Query failed after ${formatDuration(current.durationMs)}` : "Cannot run query";
    body = (
      <div className="h-full overflow-auto p-4">
        <div className="mx-auto flex max-w-[960px] gap-3 rounded-lg border border-[var(--accent-6-line)] bg-[var(--err-bg)] p-4">
          <IconTile icon={<TriangleAlert />} hue="rose" glow />
          <div className="min-w-0 flex-1">
            <div className="flex flex-wrap items-center gap-2 font-semibold text-[var(--err)]">
              {title}
              {outcomes.length > 1 && <Badge tone="err">Statement {resultIdx + 1} of {outcomes.length}</Badge>}
            </div>
            <pre className="mono mt-2 whitespace-pre-wrap break-words rounded-md bg-[var(--bg)] p-3 text-[12px] leading-[18px] text-[var(--text)] shadow-[inset_0_0_0_1px_var(--accent-6-line)]">{current.error}</pre>
            {!current.cancelled && !current.skipped && (
              <div className="mt-3 flex gap-2">
                <Button size="sm" variant="primary" icon={<VyxIcon />} onClick={p.onFixError}>Fix with {AI_NAME}</Button>
                <Button size="sm" icon={<Wrench />} onClick={p.onDiagnose}>Diagnose error</Button>
              </div>
            )}
          </div>
        </div>
      </div>
    );
  } else if (viz && result) {
    body = <div className="h-full p-3"><VizChart type={viz.type} config={viz.config} result={result} name={viz.name} /></div>;
  } else if (viz) {
    body = <Placeholder art="chart" title="Nothing to draw yet" hint="Run the query to fill this visualization." />;
  } else if (!result) {
    body = <Placeholder art="data" title="Statement completed" hint={current?.ok ? `It ran in ${formatDuration(current.result.duration_ms)} and returned no result set.` : "It returned no result set."} />;
  } else {
    body = <DataGrid key={result.statement_id} ref={grid} columns={result.columns} rows={result.rows} truncated={result.truncated ? "Result limit reached, more rows exist" : false} footer={false} download={false} onViewChange={setCounts} />;
  }

  const showFooter = !!p.run && p.run.status === "done" && !!result;
  const ranAt = ranLabel(current ? current.finishedAt : 0, now);

  return (
    <div className="relative flex h-full min-h-0 flex-col bg-[var(--bg)]">
      {header}
      <div className="flex min-h-0 flex-1">
        <div className="min-h-0 min-w-0 flex-1">{body}</div>
        {toolbar && detailsOpen && result && <ColumnDetails result={result} onClose={() => setDetailsOpen(false)} />}
      </div>
      {showFooter && result && (
        <div className="flex h-9 shrink-0 items-center gap-4 border-t border-[var(--divider)] bg-[var(--surface-1)] px-3 text-[12px] text-[var(--muted)]">
          <span className="inline-flex items-center gap-1.5 tnum"><Rows3 size={14} style={{ color: hueColor("cyan") }} />{onTable && counts ? rowCountLabel(counts) : `${result.row_count.toLocaleString()} ${result.row_count === 1 ? "row" : "rows"}`}</span>
          {result.truncated && <Badge tone="warn" icon={<TriangleAlert />}>Limit reached</Badge>}
          <span className="inline-flex items-center gap-1.5 tnum"><Timer size={14} style={{ color: hueColor("amber") }} />{(result.duration_ms / 1000).toFixed(3)}s runtime</span>
          {result.ai && <Badge tone={result.ai.errors ? "warn" : "neutral"}>Document functions: {aiSummary(result.ai)}</Badge>}
          <Button variant="link" size="sm" icon={<Gauge />} onClick={() => p.onOpenProfile(result.statement_id)}>See performance</Button>
          <span className="ml-auto" title={ranAt.title}>{ranAt.text}</span>
        </div>
      )}
    </div>
  );
}

function ColumnDetails({ result, onClose }: { result: ExecResult; onClose: () => void }) {
  const stats = useMemo(() => result.columns.map((c, i) => {
    const vals = result.rows.map((r) => r[i]);
    const distinct = new Set<string>();
    let nulls = 0, numeric = true, min = Infinity, max = -Infinity;
    for (const v of vals) {
      if (v === null) { nulls++; continue; }
      distinct.add(plainText(v));
      const n = typeof v === "boolean" ? Number.NaN : Number(v);
      if (Number.isFinite(n)) { if (n < min) min = n; if (n > max) max = n; } else numeric = false;
    }
    const hasNumbers = numeric && nulls < vals.length;
    return { name: c.name, type: c.type, nulls, share: vals.length > 0 ? nulls / vals.length : 0, distinct: distinct.size, min: hasNumbers ? min : null, max: hasNumbers ? max : null };
  }), [result]);
  return (
    <aside className="flex w-[300px] shrink-0 flex-col border-l border-[var(--divider)] bg-[var(--surface-1)]" aria-label="Column details">
      <div className="flex h-10 shrink-0 items-center gap-2 border-b border-[var(--divider)] pl-3 pr-1.5">
        <IconTile icon={<Columns3 />} hue="cyan" size="sm" />
        <span className="font-semibold">Column details</span>
        <Badge className="ml-1">{stats.length}</Badge>
        <IconButton label="Close column details" icon={<X />} size="sm" onClick={onClose} className="ml-auto" />
      </div>
      <div className="min-h-0 flex-1 overflow-auto p-2">
        {stats.map((s) => (
          <div key={s.name} className="mb-2 rounded-lg border border-[var(--line)] bg-[var(--surface-2)] p-3">
            <div className="flex items-center gap-2 font-semibold"><ColumnGlyph type={s.type} /><span className="truncate">{s.name}</span><span className="ml-auto text-[12px] font-normal text-[var(--muted)]">{s.type}</span></div>
            <div className="mt-2 grid grid-cols-2 gap-x-3 gap-y-0.5 text-[12px] text-[var(--muted)]">
              <span>Nulls</span><span className="tnum text-right text-[var(--text)]">{s.nulls.toLocaleString()}</span>
              <span>Distinct</span><span className="tnum text-right text-[var(--text)]">{s.distinct.toLocaleString()}</span>
              {s.min !== null && <><span>Min</span><span className="tnum text-right text-[var(--text)]">{s.min}</span><span>Max</span><span className="tnum text-right text-[var(--text)]">{s.max}</span></>}
            </div>
            <div className="mt-2 h-1 overflow-hidden rounded-full bg-[var(--surface-4)]" title={`${(s.share * 100).toFixed(1)}% null`}>
              <div className="h-full rounded-full bg-[var(--warn)]" style={{ width: `${s.share * 100}%` }} />
            </div>
          </div>
        ))}
      </div>
    </aside>
  );
}
