// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useRef, useState, type ReactNode } from "react";
import { Plus, Search, Table2 } from "lucide-react";
import { IconButton, Input, Popover } from "@/components/shell";
import type { DataStates, Dataset } from "../types";
import { KindIcon, columnKinds } from "./ui";

export type FieldChoice = { datasetId: string; field: string };

/** "+" button that opens a searchable list of dataset fields. `datasets` limits which datasets are offered. */
export default function FieldPicker({ datasets, states, onPick, label, trigger }: {
  datasets: Dataset[];
  states: DataStates;
  onPick: (c: FieldChoice) => void;
  label: string;
  trigger?: ReactNode;
}) {
  const [open, setOpen] = useState(false);
  const [q, setQ] = useState("");
  const anchor = useRef<HTMLSpanElement>(null);
  const close = () => { setOpen(false); setQ(""); };

  return (
    <>
      <span ref={anchor} className="inline-flex" onClick={() => setOpen((o) => !o)}>
        {trigger ?? <IconButton label={label} icon={<Plus />} size="sm" tooltip={false} />}
      </span>
      <Popover anchorRef={anchor} open={open} onClose={close} align="end" className="max-h-[360px] w-[300px] overflow-auto" label={label}>
        <div className="sticky top-0 z-10 border-b border-[var(--divider)] bg-[var(--raised)] p-2">
          <Input autoFocus value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search fields" aria-label="Search fields" wrapperClassName="w-full" leading={<Search />} />
        </div>
        {datasets.length === 0 && <div className="px-3 py-3 text-[var(--muted)]">Add a dataset in the Data tab first.</div>}
        {datasets.map((d) => {
          const s = states[d.id];
          const data = s?.status === "ok" ? s.data : null;
          const kinds = columnKinds(data);
          const cols = (data?.columns ?? []).filter((c) => c.toLowerCase().includes(q.toLowerCase()));
          return (
            <div key={d.id} className="pb-1">
              <div className="flex h-8 items-center gap-2 px-3 font-semibold"><Table2 size={14} className="text-[var(--muted)]" /><span className="truncate">{d.name}</span></div>
              {!data && <div className="px-9 py-1 text-[var(--muted)]">{s?.status === "error" ? "This dataset has an error. Fix it in the Data tab." : s?.status === "loading" ? "Running dataset" : "Run the dataset to list its fields."}</div>}
              {cols.map((c) => (
                <button key={c} type="button" onClick={() => { onPick({ datasetId: d.id, field: c }); close(); }}
                  className="flex h-8 w-full items-center gap-2 pl-8 pr-3 text-left hover:bg-[var(--hover)]">
                  <KindIcon kind={kinds[c]} /><span className="truncate">{c}</span>
                </button>
              ))}
              {data && cols.length === 0 && <div className="px-9 py-1 text-[var(--muted)]">No matching fields</div>}
            </div>
          );
        })}
      </Popover>
    </>
  );
}
