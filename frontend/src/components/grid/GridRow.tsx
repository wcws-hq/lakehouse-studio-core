// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { memo, type CSSProperties, type ReactNode } from "react";
import { Badge, cx } from "@/components/shell";
import { displayText, plainText } from "./format";
import { ROW_H, type Layout, type LayoutColumn } from "./layout";
import type { CellAt } from "./model";

export type RowProps = {
  /** Position in the sorted, filtered view; also the row number shown in the gutter. */
  index: number;
  /** Row number in the data. */
  src: number;
  top: number;
  at: CellAt;
  layout: Layout;
  /** Window of scrolling columns: [from, to) into layout.center, with the space left and right of it. */
  from: number;
  to: number;
  padLeft: number;
  padRight: number;
  /** Selected column range on this row (visual indexes), -1 when none. */
  selFrom: number;
  selTo: number;
  /** Visual index of the focused cell when it is on this row. */
  focus: number;
};

function Value({ v, kind }: { v: unknown; kind: LayoutColumn["kind"] }): ReactNode {
  if (v === null || v === undefined) return <span className="dg-null">NULL</span>;
  if (kind === "boolean") {
    const on = v === true || v === "true";
    return <Badge tone={on ? "ok" : "neutral"} dot className="h-[18px]! text-[11px]!">{on ? "true" : "false"}</Badge>;
  }
  return displayText(v, kind);
}

function cellStyle(col: LayoutColumn): CSSProperties {
  if (col.pin === "start") return { width: col.width, left: col.offset };
  if (col.pin === "end") return { width: col.width, right: col.offset };
  return { width: col.width };
}

function GridRowImpl({ index, src, top, at, layout, from, to, padLeft, padRight, selFrom, selTo, focus }: RowProps) {
  const cell = (col: LayoutColumn) => {
    const v = at(src, col.src);
    const kind = col.kind;
    const long = v !== null && v !== undefined && kind !== "boolean" && kind !== "number";
    return (
      <div key={col.id} role="gridcell" data-c={col.visual} data-pin={col.pin ?? undefined} data-edge={col.edge ? col.pin ?? undefined : undefined}
        data-sel={col.visual >= selFrom && col.visual <= selTo ? "" : undefined} data-focus={col.visual === focus ? "" : undefined}
        title={long ? plainText(v).slice(0, 1000) : undefined}
        className={cx("dg-cell", kind === "number" && "dg-num", (kind === "nested" || kind === "binary") && "mono text-[12px]")} style={cellStyle(col)}>
        <Value v={v} kind={kind} />
      </div>
    );
  };
  return (
    <div role="row" aria-rowindex={index + 2} data-r={index} data-odd={index % 2 === 1 ? "" : undefined} className="dg-row" style={{ transform: `translateY(${top}px)`, height: ROW_H, width: layout.total, minWidth: "100%" }}>
      <div role="rowheader" data-gutter className="dg-cell" style={{ width: layout.gutter, left: 0 }}>{index + 1}</div>
      {layout.start.map(cell)}
      <div aria-hidden style={{ flex: "none", width: padLeft }} />
      {layout.center.slice(from, to).map(cell)}
      <div aria-hidden style={{ flex: "1 0 auto", width: padRight }} />
      {layout.end.map(cell)}
    </div>
  );
}

/** One virtual row. Memoized on primitives and the stable layout, so scrolling only mounts the rows that scrolled in. */
export const GridRow = memo(GridRowImpl);
