// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useMemo, useState } from "react";
import { ChevronDown, Database, Eye, Table2, X } from "lucide-react";
import { api } from "@/app/lib";
import { IconButton } from "@/components/shell/IconButton";
import { SearchInput } from "@/components/shell/Input";
import { Spinner } from "@/components/shell/Spinner";
import { cx } from "@/components/shell/cx";
import { SEED_MIME, type NodeSeed } from "./FlowCanvas";
import { IconTile } from "@/components/shell/IconTile";
import { GROUP_TITLE, NODE_DEFS, type NodeGroup } from "./types";

export type LeftTab = "operators" | "tables";
type TableRow = { schema: string; name: string; type: string };

function startDrag(e: React.DragEvent, seed: NodeSeed) {
  e.dataTransfer.setData(SEED_MIME, JSON.stringify(seed));
  e.dataTransfer.effectAllowed = "copy";
}

function Operators({ onAdd }: { onAdd: (seed: NodeSeed) => void }) {
  const [q, setQ] = useState("");
  const [closed, setClosed] = useState<Partial<Record<NodeGroup, boolean>>>({});
  const needle = q.trim().toLowerCase();
  return (
    <>
      <div className="px-3 pb-2"><SearchInput value={q} onValueChange={setQ} placeholder="Search for an operator..." wrapperClassName="w-full" aria-label="Search operators" /></div>
      <div className="min-h-0 flex-1 overflow-auto px-1 pb-3">
        {(["io", "transform"] as NodeGroup[]).map((g) => {
          const defs = NODE_DEFS.filter((d) => d.group === g && (!needle || d.label.toLowerCase().includes(needle) || d.hint.toLowerCase().includes(needle)));
          if (!defs.length) return null;
          const open = needle !== "" || !closed[g];
          return (
            <section key={g}>
              <button type="button" aria-expanded={open} onClick={() => setClosed((c) => ({ ...c, [g]: !c[g] }))} className="flex h-8 w-full items-center justify-between px-2 text-left text-[var(--muted)] hover:text-[var(--text)]">
                {GROUP_TITLE[g]}<ChevronDown size={16} className={cx(!open && "-rotate-90")} />
              </button>
              {open && defs.map((d) => {
                const Icon = d.icon;
                return (
                  <button key={d.type} type="button" draggable onClick={() => onAdd({ type: d.type })} onDragStart={(e) => startDrag(e, { type: d.type })}
                    className="flex w-full cursor-grab items-center gap-3 rounded-lg px-2 py-1.5 text-left hover:bg-[var(--hover)] active:cursor-grabbing">
                    <IconTile icon={<Icon />} hue={d.hue} size="sm" />
                    <span className="min-w-0"><span className="block font-semibold leading-[18px]">{d.label}</span><span className="block truncate text-[12px] leading-4 text-[var(--muted)]">{d.hint}</span></span>
                  </button>
                );
              })}
            </section>
          );
        })}
        {needle && !NODE_DEFS.some((d) => d.label.toLowerCase().includes(needle) || d.hint.toLowerCase().includes(needle)) && <div className="px-3 py-4 text-[var(--muted)]">No operator matches.</div>}
      </div>
    </>
  );
}

function Tables({ engine, onAdd }: { engine: string; onAdd: (seed: NodeSeed) => void }) {
  const [q, setQ] = useState("");
  const [loaded, setLoaded] = useState<{ engine: string; tables?: TableRow[]; error?: string } | null>(null);
  useEffect(() => {
    let alive = true;
    api<{ tables: TableRow[] }>(`/api/prep/tables?engine=${engine}`).then((d) => alive && setLoaded({ engine, tables: d.tables })).catch((e: Error) => alive && setLoaded({ engine, error: e.message }));
    return () => { alive = false; };
  }, [engine]);
  const state = loaded?.engine === engine ? loaded : null;
  const groups = useMemo(() => {
    const needle = q.trim().toLowerCase();
    const by = new Map<string, TableRow[]>();
    for (const t of state?.tables ?? []) if (!needle || `${t.schema}.${t.name}`.toLowerCase().includes(needle)) by.set(t.schema, [...(by.get(t.schema) ?? []), t]);
    return [...by.entries()];
  }, [state, q]);
  return (
    <>
      <div className="px-3 pb-2"><SearchInput value={q} onValueChange={setQ} placeholder="Search tables..." wrapperClassName="w-full" aria-label="Search tables" /></div>
      <div className="min-h-0 flex-1 overflow-auto px-1 pb-3">
        {!state && <div className="flex items-center gap-2 px-3 py-4 text-[var(--muted)]"><Spinner />Loading tables</div>}
        {state?.error && <div className="px-3 py-2 text-[var(--err)]">{state.error}</div>}
        {state?.tables && groups.length === 0 && <div className="px-3 py-4 text-[var(--muted)]">{q ? "No table matches." : `No tables found on ${engine}.`}</div>}
        {groups.map(([schema, tables]) => (
          <section key={schema} className="mb-1">
            <div className="flex h-8 items-center gap-2 px-2 font-semibold"><Database size={14} className="text-[var(--muted)]" />{schema}</div>
            {tables.map((t) => {
              const Icon = t.type === "VIEW" ? Eye : Table2;
              const seed: NodeSeed = { type: "source", config: { schema: t.schema, table: t.name }, label: t.name };
              return (
                <button key={t.name} type="button" draggable title="Click to add as a source, or drag onto the canvas" onClick={() => onAdd(seed)} onDragStart={(e) => startDrag(e, seed)}
                  className="flex h-8 w-full items-center gap-2 rounded pl-7 pr-2 text-left hover:bg-[var(--hover)]">
                  <Icon size={14} className="shrink-0 text-[var(--muted)]" /><span className="truncate">{t.name}</span>
                </button>
              );
            })}
          </section>
        ))}
      </div>
    </>
  );
}

export default function LeftPanel({ tab, engine, onAdd, onClose }: { tab: LeftTab; engine: string; onAdd: (seed: NodeSeed) => void; onClose: () => void }) {
  return (
    <aside className="flex w-[clamp(240px,22vw,300px)] shrink-0 flex-col border-r border-[var(--divider)]" aria-label={tab === "operators" ? "Operators" : "Tables"}>
      <div className="flex h-10 items-center justify-between pl-3 pr-2">
        <h2 className="text-[13px] font-semibold">{tab === "operators" ? "Operators" : "Tables"}</h2>
        <IconButton size="sm" label="Close panel" icon={<X />} onClick={onClose} />
      </div>
      {tab === "operators" ? <Operators onAdd={onAdd} /> : <Tables engine={engine} onAdd={onAdd} />}
    </aside>
  );
}
