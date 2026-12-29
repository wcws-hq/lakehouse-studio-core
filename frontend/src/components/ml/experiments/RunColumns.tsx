// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { Check, Columns3 } from "lucide-react";
import { Popover, SearchBox, cx, linkCls } from "@/components/ml/ui";
import { COLUMN_GROUPS, type ColumnDef } from "./columns";

/** Column chooser for the runs table: attributes, metrics, parameters and tags in separate groups. */
export function RunColumns({ defs, visible, onChange, onReset }: { defs: ColumnDef[]; visible: string[]; onChange: (v: string[]) => void; onReset: () => void }) {
  const [q, setQ] = useState("");
  const match = (d: ColumnDef) => d.label.toLowerCase().includes(q.toLowerCase());
  const toggle = (id: string, on: boolean) => onChange(on ? visible.filter((v) => v !== id) : [...visible, id]);
  return (
    <Popover icon={<Columns3 size={16} />} label="Columns" width={300} align="right">
      {() => (
        <div>
          <div className="px-2 pb-1"><SearchBox value={q} onChange={setQ} placeholder="Search columns" className="h-7" /></div>
          <div className="max-h-[360px] overflow-auto">
            {COLUMN_GROUPS.map((g) => {
              const inGroup = defs.filter((d) => d.group === g);
              const shown = inGroup.filter(match);
              if (shown.length === 0) return null;
              return (
                <div key={g}>
                  <div className="flex items-center justify-between px-3 pb-1 pt-2 text-[12px] font-semibold text-[var(--muted)]">
                    <span>{g}</span><span className="font-normal">{inGroup.filter((d) => visible.includes(d.id)).length}/{inGroup.length}</span>
                  </div>
                  {shown.map((d) => {
                    const on = visible.includes(d.id);
                    return (
                      <button key={d.id} type="button" onClick={() => toggle(d.id, on)} className="flex w-full items-center gap-2 px-3 py-1.5 text-left hover:bg-[var(--hover)]">
                        <span className={cx("flex h-4 w-4 shrink-0 items-center justify-center rounded-[3px] border", on ? "border-[var(--accent)] bg-[var(--accent)] text-[var(--accent-fg)]" : "border-[var(--border)]")}>{on && <Check size={12} strokeWidth={3} />}</span>
                        <span className="truncate" title={d.label}>{d.label}</span>
                      </button>
                    );
                  })}
                </div>
              );
            })}
            {defs.filter(match).length === 0 && <div className="px-3 py-2 text-[var(--muted)]">No matching columns</div>}
          </div>
          <div className="mt-1 border-t border-[var(--divider)] px-3 pt-2"><button type="button" className={linkCls} onClick={onReset}>Reset to default</button></div>
        </div>
      )}
    </Popover>
  );
}
