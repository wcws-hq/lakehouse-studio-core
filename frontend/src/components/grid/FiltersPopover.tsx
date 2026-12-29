// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import type { RefObject } from "react";
import { Filter, Plus, X } from "lucide-react";
import { Button, IconButton, IconTile, Input, Popover, Select } from "@/components/shell";
import { ColumnGlyph } from "./ColumnGlyph";
import type { ColumnKind } from "./kinds";
import { defaultFilter, opsFor, type ColumnFilterValue } from "./model";
import type { GridColumn } from "./types";

export type FilterRow = { col: number; value: ColumnFilterValue };

type Props = {
  anchorRef: RefObject<HTMLElement | null>;
  open: boolean;
  onClose: () => void;
  columns: readonly GridColumn[];
  kinds: readonly ColumnKind[];
  filters: FilterRow[];
  onChange: (col: number, value: ColumnFilterValue | undefined) => void;
  onClearAll: () => void;
};

/** Edits every column filter in one place. Rows with missing operands are shown but do not hide anything yet. */
export function FiltersPopover({ anchorRef, open, onClose, columns, kinds, filters, onChange, onClearAll }: Props) {
  const used = new Set(filters.map((f) => f.col));
  const free = columns.findIndex((_, i) => !used.has(i));
  return (
    <Popover anchorRef={anchorRef} open={open} onClose={onClose} align="start" className="w-[560px] max-w-[calc(100vw-16px)] p-4" role="dialog" label="Filter displayed data">
      <div className="mb-3 flex items-center gap-3">
        <IconTile icon={<Filter />} hue="blue" />
        <div className="min-w-0">
          <div className="font-semibold leading-5">Filter displayed data</div>
          <div className="text-[12px] text-[var(--muted)]">Rows are filtered in the browser. The query does not run again.</div>
        </div>
      </div>
      <div className="flex flex-col gap-2">
        {filters.map(({ col, value }) => {
          const kind = kinds[col];
          const ops = opsFor(kind);
          const inputs = ops.find((o) => o.op === value.op)?.inputs ?? 1;
          return (
            <div key={col} className="flex items-center gap-2">
              <Select<string> value={String(col)} aria-label="Column" className="min-w-0 w-[160px]"
                options={columns.map((c, i) => ({ value: String(i), label: <span className="flex items-center gap-2"><ColumnGlyph type={c.type ?? "STRING"} />{c.name}</span>, disabled: i !== col && used.has(i) }))}
                onChange={(v) => { onChange(col, undefined); onChange(Number(v), defaultFilter(kinds[Number(v)])); }} />
              <Select<string> value={value.op} aria-label="Condition" className="min-w-0 w-[150px]" options={ops.map((o) => ({ value: o.op, label: o.label }))}
                onChange={(op) => onChange(col, { ...value, op: op as ColumnFilterValue["op"] })} />
              {inputs >= 1 && (
                <Input autoFocus={value.value === ""} aria-label="Value" inputMode={kind === "number" ? "decimal" : undefined} value={value.value} placeholder={kind === "date" ? "2024-01-31" : "Value"} wrapperClassName="min-w-0 flex-1"
                  onChange={(e) => onChange(col, { ...value, value: e.target.value })} />
              )}
              {inputs === 2 && (
                <Input aria-label="Second value" inputMode={kind === "number" ? "decimal" : undefined} value={value.value2} placeholder="and" wrapperClassName="min-w-0 flex-1"
                  onChange={(e) => onChange(col, { ...value, value2: e.target.value })} />
              )}
              <IconButton label="Remove filter" icon={<X />} size="sm" onClick={() => onChange(col, undefined)} />
            </div>
          );
        })}
        {filters.length === 0 && <div className="rounded-lg border border-dashed border-[var(--line-strong)] px-3 py-4 text-center text-[var(--muted)]">No filters yet. Add one to narrow the rows on screen.</div>}
      </div>
      <div className="mt-4 flex items-center gap-2">
        <Button size="sm" icon={<Plus />} disabled={free < 0} onClick={() => onChange(free, defaultFilter(kinds[free]))}>Add filter</Button>
        {filters.length > 0 && <Button size="sm" variant="ghost" onClick={onClearAll}>Clear all</Button>}
      </div>
    </Popover>
  );
}
