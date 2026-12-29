// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { useRef, useState, type ReactNode } from "react";
import { Calendar, Check, ChevronDown, ChevronLeft, ChevronRight, Database, EllipsisVertical, Eye, EyeOff, Library, MessageSquare, Play, Plus, Save, Server, Share2, Sparkles, Square, Zap } from "lucide-react";
import { AI_NAME } from "@/lib/brand";
import { Badge, Button, IconButton, IconTile, Menu, Popover, SearchInput, StatusDot, cx, type BadgeTone, type MenuEntry } from "@/components/shell";
import { useCapabilities } from "@/components/shell/useCapabilities";
import type { ComputeOption } from "./useCompute";
import type { SchemaRow } from "./useCatalog";

const LIMITS = [100, 1000, 10000, 100000];

function sizeAbbreviation(size: string): string {
  const m = /^(\d+)?X?-?(Small|Medium|Large)$/i.exec(size.replace(/\s+/g, ""));
  if (!m) return size;
  const base = { small: "S", medium: "M", large: "L" }[m[2].toLowerCase()] ?? "";
  const xs = size.toLowerCase().includes("x-") || /^\d?x/i.test(size) ? `${m[1] ?? ""}X` : "";
  return `${xs}${base}`;
}

const STATE_TONE: Record<string, BadgeTone> = { Running: "ok", Starting: "warn", Stopping: "warn", Stopped: "neutral" };

/** The AI colour of the toolbar: violet, so Vyx actions read as one family. */
const VYX_BUTTON = "inline-flex h-8 cursor-pointer items-center gap-1.5 border border-[var(--accent-2-line)] bg-[var(--accent-2-bg)] text-[13px] font-medium text-[var(--accent-2)] hover:brightness-125 focus-visible:z-10";

function RunButton({ label, running, onRun, onCancel, runAll, onRunAll, limit, onLimit, onRunDownload }: {
  label: string; running: boolean; onRun: () => void; onCancel: () => void; runAll: boolean; onRunAll: (v: boolean) => void; limit: number; onLimit: (n: number) => void;
  onRunDownload: (kind: "csv" | "tsv" | "json") => void;
}) {
  const { resultsDownload } = useCapabilities();
  if (running) {
    return <Button variant="danger" icon={<Square className="fill-current" />} onClick={onCancel} data-testid="run-button" className="min-w-[96px]">Cancel</Button>;
  }
  const tick = <Check size={16} className="ml-4 text-[var(--accent-text)]" />;
  const blank = <span className="ml-4 w-4" />;
  const items: MenuEntry[] = [
    { label: "Run all statements", trailing: runAll ? tick : blank, onSelect: () => onRunAll(!runAll) },
    { type: "separator" },
    { type: "label", label: "Row limit" },
    ...LIMITS.map((l) => ({ label: `LIMIT ${l.toLocaleString()}`, trailing: limit === l ? tick : blank, onSelect: () => onLimit(l) })),
    ...(resultsDownload ? [
      { type: "separator" } as const,
      { label: "Run and download all rows", items: [
        { label: "Download CSV", onSelect: () => onRunDownload("csv") },
        { label: "Download TSV", onSelect: () => onRunDownload("tsv") },
        { label: "Download JSON", onSelect: () => onRunDownload("json") },
      ] },
    ] : []),
  ];
  const half = "inline-flex h-8 cursor-pointer items-center justify-center outline-none hover:bg-white/10 focus-visible:bg-white/15 [&_svg]:size-3.5";
  return (
    <div className="ls-primary flex shrink-0 overflow-hidden rounded text-[13px] font-medium">
      <button type="button" onClick={onRun} data-testid="run-button" className={cx(half, "gap-1.5 px-3.5")}><Play className="fill-current" />{label}</button>
      <Menu items={items} trigger={<button type="button" aria-label="Run options" className={cx(half, "w-8 border-l border-white/25")}><ChevronDown className="!size-4" /></button>} />
    </div>
  );
}

function CatalogPicker({ rows, catalog, schema, compact = false, onPick }: { rows: SchemaRow[]; catalog: string; schema: string; compact?: boolean; onPick: (catalog: string, schema: string) => void }) {
  const [open, setOpen] = useState(false);
  const [q, setQ] = useState("");
  const [stage, setStage] = useState<string | null>(null);
  const btn = useRef<HTMLButtonElement>(null);
  const catalogs = [...new Set(rows.map((r) => r.catalog))];
  const needle = q.trim().toLowerCase();
  const close = () => { setOpen(false); setStage(null); setQ(""); };
  const list = stage === null
    ? catalogs.filter((c) => !needle || c.toLowerCase().includes(needle)).map((c) => ({ key: c, label: c, pick: () => setStage(c) }))
    : rows.filter((r) => r.catalog === stage && (!needle || r.schema.toLowerCase().includes(needle))).map((r) => ({ key: r.schema, label: r.schema, pick: () => { onPick(r.catalog, r.schema); close(); } }));
  return (
    <>
      <Button ref={btn} aria-label="Catalog and schema" aria-expanded={open} onClick={() => setOpen((o) => !o)}
        icon={<Database className="text-[var(--accent-3)]" />} iconRight={<ChevronDown className="text-[var(--muted)]" />}>
        {!compact && <><span className="text-[var(--muted)]">{catalog || "catalog"}</span><span className="text-[var(--faint)]">/</span></>}
        <span className="max-w-[120px] truncate font-semibold" title={`${catalog || "catalog"}.${schema || "default"}`}>{schema || "default"}</span>
      </Button>
      <Popover anchorRef={btn} open={open} onClose={close} className="w-[300px] p-0">
        <div className="p-2">
          <SearchInput autoFocus value={q} onValueChange={setQ} placeholder={stage === null ? "Search catalogs" : `Search schemas in ${stage}`} aria-label="Search" wrapperClassName="w-full" />
        </div>
        {stage !== null && (
          <button type="button" onClick={() => { setStage(null); setQ(""); }} className="flex h-8 w-full items-center gap-1.5 px-3 text-left text-[var(--muted)] hover:bg-[var(--hover)]">
            <ChevronLeft size={14} />All catalogs<span className="text-[var(--text)]">/ {stage}</span>
          </button>
        )}
        <div className="max-h-[320px] overflow-auto px-1 pb-1">
          {list.map((i) => (
            <button key={i.key} type="button" onClick={i.pick}
              className={cx("flex h-8 w-full items-center gap-2 rounded-md px-2 text-left hover:bg-[var(--hover)]", (stage === null ? i.key === catalog : i.key === schema) && "bg-[var(--selected)]")}>
              <IconTile icon={stage === null ? <Library /> : <Database />} hue={stage === null ? "violet" : "cyan"} size="xs" />
              <span className="min-w-0 flex-1 truncate">{i.label}</span>
              {stage === null && <ChevronRight size={14} className="text-[var(--muted)]" />}
              {stage !== null && i.key === schema && <Check size={14} className="text-[var(--accent-text)]" />}
            </button>
          ))}
          {list.length === 0 && <div className="px-3 py-3 text-center text-[var(--muted)]">{needle ? "Nothing matches your search." : stage === null ? "No catalogs found." : "No schemas in this catalog."}</div>}
        </div>
      </Popover>
    </>
  );
}

function ComputePicker({ compute, options, onPick, compact, loaded }: { compute: ComputeOption | null; options: ComputeOption[]; onPick: (key: string) => void; compact: boolean; loaded: boolean }) {
  const [open, setOpen] = useState(false);
  const btn = useRef<HTMLButtonElement>(null);
  const warehouses = options.filter((o) => o.kind === "warehouse");
  const engines = options.filter((o) => o.kind === "engine");
  const state = compute?.warehouse?.state;
  const Icon = compute?.kind === "engine" ? Server : Zap;
  const pick = (k: string) => { onPick(k); setOpen(false); };
  return (
    <>
      <Button ref={btn} onClick={() => setOpen((o) => !o)} aria-expanded={open} aria-label="Compute" title={compute ? `${compute.name}${state ? ` (${state})` : ""}` : "Choose compute"}
        className={compact ? "w-8 px-0" : "w-[224px] justify-start"}>
        {compact ? <StatusDot tone={state ? STATE_TONE[state] : "ok"} /> : (
          <>
            <IconTile icon={<Icon />} hue={compute?.kind === "engine" ? "violet" : "cyan"} size="xs" />
            <span className="min-w-0 flex-1 truncate text-left">{compute ? compute.name : loaded ? "Choose compute" : "Loading"}</span>
            {compute?.warehouse && <Badge tone={STATE_TONE[compute.warehouse.state]} dot>{sizeAbbreviation(compute.warehouse.size)}</Badge>}
            <ChevronDown className="shrink-0 text-[var(--muted)]" />
          </>
        )}
      </Button>
      <Popover anchorRef={btn} open={open} onClose={() => setOpen(false)} align="end" className="w-[420px] py-1">
        <div className="max-h-[420px] overflow-auto px-1">
          <div className="px-2 pb-1 pt-2 text-[12px] font-medium text-[var(--muted)]">SQL warehouses</div>
          {warehouses.map((o) => {
            const w = o.warehouse!;
            return (
              <button key={o.key} type="button" onClick={() => pick(o.key)} className={cx("block w-full rounded-md px-2 py-2 text-left hover:bg-[var(--hover)]", compute?.key === o.key && "bg-[var(--selected)]")}>
                <div className="flex items-center gap-2">
                  <IconTile icon={<Zap />} hue="cyan" size="sm" />
                  <span className="flex-1 truncate font-semibold">{o.name}</span>
                  <Badge tone={STATE_TONE[w.state]} dot>{w.state}</Badge>
                </div>
                <div className="mt-1.5 grid grid-cols-[60px_1fr] gap-y-0.5 pl-8 text-[12px] text-[var(--muted)]">
                  <span>Size</span><span className="text-right text-[var(--text)]">{w.size}</span><span>Type</span><span className="text-right text-[var(--text)]">{w.type}</span><span>Engine</span><span className="text-right text-[var(--text)]">{w.engine}</span>
                </div>
              </button>
            );
          })}
          {warehouses.length === 0 && <div className="px-2 py-2 text-[var(--muted)]">No SQL warehouses yet.</div>}
          <div className="mx-1 mt-1 border-t border-[var(--divider)] px-1 pb-1 pt-2 text-[12px] font-medium text-[var(--muted)]">Engines (direct)</div>
          {engines.map((o) => (
            <button key={o.key} type="button" onClick={() => pick(o.key)} className={cx("flex h-9 w-full items-center gap-2 rounded-md px-2 text-left hover:bg-[var(--hover)]", compute?.key === o.key && "bg-[var(--selected)]")}>
              <IconTile icon={<Server />} hue="violet" size="sm" /><span className="flex-1">{o.name}</span>{compute?.key === o.key && <Check size={14} className="text-[var(--accent-text)]" />}
            </button>
          ))}
        </div>
        <div className="mt-1 border-t border-[var(--divider)] p-1">
          <Link href="/compute/sql-warehouses" className="flex h-8 items-center rounded-md px-2 hover:bg-[var(--hover)]">Manage SQL warehouses</Link>
          <Link href="/compute/sql-warehouses?create=1" className="flex h-8 items-center gap-1.5 rounded-md px-2 text-[var(--accent-text)] hover:bg-[var(--hover)]"><Plus size={14} />Create SQL warehouse</Link>
        </div>
      </Popover>
    </>
  );
}

function assistItems(p: Pick<Props, "onGenerate" | "onAssist" | "onOpenPanel" | "panelOpen">): MenuEntry[] {
  return [
    { label: "Generate with AI", shortcut: "Cmd+I", icon: <Sparkles />, onSelect: p.onGenerate },
    { type: "separator" },
    { label: "Explain the query", onSelect: () => p.onAssist("explain") },
    { label: "Optimize the query", onSelect: () => p.onAssist("optimize") },
    { label: "Add comments", onSelect: () => p.onAssist("comment") },
    { label: "Fix the last error", onSelect: () => p.onAssist("fix") },
    { type: "separator" },
    { label: `${p.panelOpen ? "Close" : "Open"} the ${AI_NAME} chat panel`, onSelect: p.onOpenPanel },
  ];
}

type Props = {
  compact: boolean;
  /** Narrower still: the status and the three small toggles are left out (the menu has the same actions). */
  tight: boolean;
  run: Parameters<typeof RunButton>[0];
  status: ReactNode;
  catalogPicker: Parameters<typeof CatalogPicker>[0];
  more: MenuEntry[];
  onGenerate: () => void;
  generateActive: boolean;
  /** Explain opens the chat panel; Optimize, Add comments and Fix come back as an inline diff in the editor. */
  onAssist: (kind: "explain" | "optimize" | "comment" | "fix") => void;
  onOpenPanel: () => void;
  panelOpen: boolean;
  computePicker: Parameters<typeof ComputePicker>[0];
  onSchedule: () => void;
  onSave: () => void;
  dirty: boolean;
  saveTitle: string;
  commentsCount: number;
  commentsActive: boolean;
  onComments: () => void;
  onShare: () => void;
  resultsOpen: boolean;
  onToggleResults: () => void;
};

/** One row of editor actions: run, catalog, menu, assistant, compute, hide results, schedule, save, comments, share. */
export default function Toolbar(p: Props) {
  const iconOnly = p.compact;
  return (
    <div className="flex min-h-12 shrink-0 flex-wrap items-center gap-x-2 gap-y-1.5 border-b border-[var(--divider)] px-3 py-1.5 [&>*]:shrink-0">
      <RunButton {...p.run} />
      {!p.tight && p.status}
      <CatalogPicker {...p.catalogPicker} compact={iconOnly} />
      <div className="ml-auto flex items-center gap-2">
        <Menu items={p.more} align="end" trigger={<IconButton label="Open menu" icon={<EllipsisVertical />} />} />
        <div className="flex">
          <button type="button" onClick={p.onGenerate} aria-pressed={p.generateActive} title={`Describe a query and let ${AI_NAME} write the SQL (Cmd+I)`}
            className={cx(VYX_BUTTON, "rounded-l px-3", p.generateActive && "shadow-[0_0_18px_-6px_var(--accent-2)]")}>
            <Sparkles size={14} />{!iconOnly && "Generate"}
          </button>
          <Menu align="end" items={assistItems(p)} trigger={
            <button type="button" aria-label={`${AI_NAME} actions`} className={cx(VYX_BUTTON, "w-7 justify-center rounded-r border-l-0")}><ChevronDown size={14} /></button>} />
        </div>
        <ComputePicker {...p.computePicker} compact={iconOnly} />
        {!p.tight && (
          <div className="flex items-center gap-0.5 rounded-lg border border-[var(--line)] bg-[var(--surface-1)] p-0.5">
            <IconButton label={p.resultsOpen ? "Hide results" : "Show results"} icon={p.resultsOpen ? <EyeOff /> : <Eye />} size="sm" onClick={p.onToggleResults} />
            <IconButton label="Schedule" icon={<Calendar />} size="sm" onClick={p.onSchedule} />
            <span className="relative">
              <IconButton label={p.commentsCount > 0 ? `Comments (${p.commentsCount})` : "Comments"} icon={<MessageSquare />} size="sm" active={p.commentsActive} onClick={p.onComments} />
              {p.commentsCount > 0 && <span className="pointer-events-none absolute -right-1 -top-1 grid min-w-3.5 place-items-center rounded-full bg-[var(--accent)] px-1 text-[10px] leading-3.5 text-[var(--accent-fg)]">{p.commentsCount}</span>}
            </span>
          </div>
        )}
        <span className="relative">
          <Button icon={<Save className={p.dirty ? "text-[var(--accent-text)]" : undefined} />} onClick={p.onSave} title={p.saveTitle} aria-label={p.saveTitle}>{!iconOnly && "Save"}</Button>
          {p.dirty && <span className="pointer-events-none absolute -right-0.5 -top-0.5 size-2 rounded-full bg-[var(--accent)] shadow-[0_0_8px_var(--accent)]" />}
        </span>
        <Button icon={<Share2 />} onClick={p.onShare} title="Share" aria-label="Share">{!iconOnly && "Share"}</Button>
      </div>
    </div>
  );
}
