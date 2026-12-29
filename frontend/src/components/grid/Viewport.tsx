// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useMemo, useRef, useState, type KeyboardEvent, type MouseEvent, type ReactNode } from "react";
import { useVirtualizer } from "@tanstack/react-virtual";
import { MenuList, Popover, copyText, type MenuEntry } from "@/components/shell";
import { CellViewer } from "./CellViewer";
import { cellsToTsv } from "./export";
import { isExpandable, plainText, prettyText } from "./format";
import { GridRow } from "./GridRow";
import { HeaderCell, type HeaderActions, type SortInfo } from "./HeaderCell";
import { HEAD_H, ROW_H, type Layout } from "./layout";
import type { CellAt } from "./model";
import type { GridColumn } from "./types";

type Sel = { ar: number; ac: number; fr: number; fc: number };
type Overlay = { kind: "menu" | "view"; r: number; c: number; x: number; y: number; w: number; h: number };

type Props = {
  layout: Layout;
  columns: readonly GridColumn[];
  at: CellAt;
  /** Source row for each displayed row; null when the view is the data in its own order. */
  viewIdx: Uint32Array | null;
  count: number;
  sorts: ReadonlyMap<number, SortInfo>;
  filtered: ReadonlySet<number>;
  actions: Pick<HeaderActions, "toggleSort" | "setSort" | "clearSort" | "pin" | "hide" | "fit" | "openFilter" | "startResize">;
  /** Height follows the rows instead of filling the parent. */
  fit: boolean;
  busy: boolean;
  empty: ReactNode;
  onFilterValue: (col: number, value: unknown) => void;
};

const clamp = (n: number, lo: number, hi: number) => Math.max(lo, Math.min(hi, n));

/** Scrolling area: sticky header, windowed rows and columns, cell selection, keyboard navigation, copy and the context menu. */
export default function Viewport(p: Props) {
  const { layout: L, count, viewIdx, at, columns } = p;
  const scroller = useRef<HTMLDivElement>(null);
  const anchor = useRef<HTMLDivElement>(null);
  const drag = useRef<"cell" | "row" | null>(null);
  const nCols = L.all.length;
  const layoutSig = useMemo(() => L.all.map((c) => c.id).join(","), [L.all]);
  const [sel, setSel] = useState<Sel | null>(null);
  const [selSig, setSelSig] = useState(layoutSig);
  const [overlay, setOverlay] = useState<Overlay | null>(null);
  // a different column set or order makes a stored range point at other columns
  if (selSig !== layoutSig) { setSelSig(layoutSig); setSel(null); }

  const margin = L.gutter + L.startWidth;
  // eslint-disable-next-line react-hooks/incompatible-library -- TanStack Virtual returns unmemoizable functions; React Compiler skipping this component is intended
  const rowV = useVirtualizer({
    count, getScrollElement: () => scroller.current, estimateSize: () => ROW_H, overscan: 12,
    scrollMargin: HEAD_H, scrollPaddingStart: HEAD_H, initialRect: { width: 1200, height: 640 },
  });
  const colV = useVirtualizer({
    horizontal: true, count: L.center.length, getScrollElement: () => scroller.current, estimateSize: (i) => L.center[i].width, getItemKey: (i) => L.center[i].id,
    overscan: 2, scrollMargin: margin, scrollPaddingStart: margin, scrollPaddingEnd: L.endWidth, initialRect: { width: 1200, height: 640 },
  });
  useEffect(() => { colV.measure(); }, [colV, L]);
  useEffect(() => {
    const up = () => { drag.current = null; };
    window.addEventListener("mouseup", up);
    return () => window.removeEventListener("mouseup", up);
  }, []);

  const vcols = colV.getVirtualItems();
  const from = vcols.length > 0 ? vcols[0].index : 0;
  const to = vcols.length > 0 ? vcols[vcols.length - 1].index + 1 : 0;
  const padLeft = vcols.length > 0 ? vcols[0].start - margin : 0;
  const padRight = vcols.length > 0 ? L.centerWidth - (vcols[vcols.length - 1].end - margin) : 0;

  const srcRow = (r: number) => (viewIdx ? viewIdx[r] : r);
  const valueAt = (r: number, c: number) => at(srcRow(r), L.all[c].src);

  const range = sel && { r0: Math.min(sel.ar, sel.fr), r1: Math.max(sel.ar, sel.fr), c0: Math.min(sel.ac, sel.fc), c1: Math.max(sel.ac, sel.fc) };
  const multi = !!range && (range.r0 !== range.r1 || range.c0 !== range.c1);

  function copyRange() {
    if (!range) return;
    if (!multi) {
      void copyText(plainText(valueAt(range.r0, range.c0)), "Cell");
      return;
    }
    const grid: unknown[][] = [];
    for (let r = range.r0; r <= range.r1; r++) {
      const line: unknown[] = [];
      for (let c = range.c0; c <= range.c1; c++) line.push(valueAt(r, c));
      grid.push(line);
    }
    void copyText(cellsToTsv(grid), `${((range.r1 - range.r0 + 1) * (range.c1 - range.c0 + 1)).toLocaleString()} cells`);
  }

  function copyRow(r: number, as: "tsv" | "json") {
    if (as === "tsv") {
      void copyText(cellsToTsv([L.all.map((c) => at(srcRow(r), c.src))]), "Row");
      return;
    }
    const obj = Object.fromEntries(L.all.map((c) => [columns[c.src].name, at(srcRow(r), c.src)]));
    void copyText(JSON.stringify(obj, null, 2), "Row as JSON");
  }

  function copyColumn(src: number) {
    const out: string[] = [];
    for (let r = 0; r < count; r++) out.push(plainText(at(srcRow(r), src)));
    void copyText(out.join("\n"), `${count.toLocaleString()} values`);
  }

  function reveal(r: number, c: number) {
    rowV.scrollToIndex(r, { align: "auto" });
    const k = c - L.start.length;
    if (k >= 0 && k < L.center.length) colV.scrollToIndex(k, { align: "auto" });
  }

  function hit(target: EventTarget | null) {
    const cell = (target as HTMLElement | null)?.closest<HTMLElement>("[data-c],[data-gutter]");
    const row = cell?.parentElement;
    if (!cell || !row || row.dataset.r === undefined) return null;
    return { r: Number(row.dataset.r), c: cell.dataset.c === undefined ? -1 : Number(cell.dataset.c), el: cell };
  }

  function onMouseDown(e: MouseEvent<HTMLDivElement>) {
    if (e.button !== 0) return;
    const h = hit(e.target);
    if (!h) return;
    if (h.c < 0) {
      drag.current = "row";
      setSel(e.shiftKey && sel ? { ...sel, fr: h.r, fc: nCols - 1 } : { ar: h.r, ac: 0, fr: h.r, fc: nCols - 1 });
    } else {
      drag.current = "cell";
      setSel(e.shiftKey && sel ? { ...sel, fr: h.r, fc: h.c } : { ar: h.r, ac: h.c, fr: h.r, fc: h.c });
    }
  }

  function onMouseOver(e: MouseEvent<HTMLDivElement>) {
    if (!drag.current) return;
    const h = hit(e.target);
    if (!h) return;
    setSel((s) => {
      if (!s) return s;
      const fc = drag.current === "row" || h.c < 0 ? s.fc : h.c;
      return s.fr === h.r && s.fc === fc ? s : { ...s, fr: h.r, fc };
    });
  }

  function closeOverlay() {
    setOverlay(null);
    scroller.current?.focus({ preventScroll: true });
  }

  function openOverlay(kind: Overlay["kind"], r: number, c: number, box: { x: number; y: number; w: number; h: number }) {
    setOverlay({ kind, r, c, ...box });
  }

  function onDoubleClick(e: MouseEvent<HTMLDivElement>) {
    const h = hit(e.target);
    if (!h || h.c < 0 || !isExpandable(valueAt(h.r, h.c), L.all[h.c].kind)) return;
    const b = h.el.getBoundingClientRect();
    openOverlay("view", h.r, h.c, { x: b.left, y: b.top, w: b.width, h: b.height });
  }

  function onContextMenu(e: MouseEvent<HTMLDivElement>) {
    const h = hit(e.target);
    if (!h || h.c < 0) return;
    e.preventDefault();
    const inside = range && h.r >= range.r0 && h.r <= range.r1 && h.c >= range.c0 && h.c <= range.c1;
    if (!inside) setSel({ ar: h.r, ac: h.c, fr: h.r, fc: h.c });
    openOverlay("menu", h.r, h.c, { x: e.clientX, y: e.clientY, w: 1, h: 1 });
  }

  function onKeyDown(e: KeyboardEvent<HTMLDivElement>) {
    // keys typed in a menu or popover bubble through the portal; only the grid itself navigates
    if (e.target !== e.currentTarget || count === 0 || nCols === 0) return;
    const mod = e.metaKey || e.ctrlKey;
    const page = Math.max(1, Math.floor(((scroller.current?.clientHeight ?? 400) - HEAD_H) / ROW_H) - 1);
    const go = (dr: number, dc: number) => {
      e.preventDefault();
      const s = sel ?? { ar: 0, ac: 0, fr: 0, fc: 0 };
      const fr = clamp(s.fr + dr, 0, count - 1);
      const fc = clamp(s.fc + dc, 0, nCols - 1);
      setSel(e.shiftKey ? { ...s, fr, fc } : { ar: fr, ac: fc, fr, fc });
      reveal(fr, fc);
    };
    const jump = (fr: number, fc: number) => {
      e.preventDefault();
      setSel(e.shiftKey && sel ? { ...sel, fr, fc } : { ar: fr, ac: fc, fr, fc });
      reveal(fr, fc);
    };
    const cur = sel ?? { ar: 0, ac: 0, fr: 0, fc: 0 };
    switch (e.key) {
      case "ArrowDown": go(sel ? (mod ? count : 1) : 0, 0); break;
      case "ArrowUp": go(sel ? (mod ? -count : -1) : 0, 0); break;
      case "ArrowRight": go(0, sel ? (mod ? nCols : 1) : 0); break;
      case "ArrowLeft": go(0, sel ? (mod ? -nCols : -1) : 0); break;
      case "PageDown": go(page, 0); break;
      case "PageUp": go(-page, 0); break;
      case "Home": jump(mod ? 0 : cur.fr, 0); break;
      case "End": jump(mod ? count - 1 : cur.fr, nCols - 1); break;
      case "Enter": {
        if (!sel || !isExpandable(valueAt(sel.fr, sel.fc), L.all[sel.fc].kind)) break;
        e.preventDefault();
        const b = scroller.current?.querySelector<HTMLElement>("[data-focus]")?.getBoundingClientRect();
        if (b) openOverlay("view", sel.fr, sel.fc, { x: b.left, y: b.top, w: b.width, h: b.height });
        break;
      }
      case "Escape": if (sel) { e.preventDefault(); setSel(null); } break;
      case "a": case "A": if (mod) { e.preventDefault(); setSel({ ar: 0, ac: 0, fr: count - 1, fc: nCols - 1 }); } break;
      case "c": case "C": if (mod && sel) { e.preventDefault(); copyRange(); } break;
    }
  }

  const actions: HeaderActions = {
    ...p.actions,
    selectColumn: (src) => {
      const v = L.all.findIndex((c) => c.src === src);
      if (v >= 0 && count > 0) { setSel({ ar: 0, ac: v, fr: count - 1, fc: v }); scroller.current?.focus({ preventScroll: true }); }
    },
    copyColumn,
    copyName: (src) => void copyText(columns[src].name, "Column name"),
  };

  const head = (col: Layout["all"][number]) => (
    <HeaderCell key={col.id} col={col} name={columns[col.src].name} type={columns[col.src].type} sort={p.sorts.get(col.src)} filtered={p.filtered.has(col.src)} actions={actions} />
  );

  const fc = sel ? sel.fc : -1;
  let menu: MenuEntry[] = [];
  let viewer: { text: string; column: GridColumn } | null = null;
  if (overlay) {
    const col = L.all[overlay.c];
    const value = valueAt(overlay.r, overlay.c);
    if (overlay.kind === "view") viewer = { text: prettyText(value), column: columns[col.src] };
    else {
      menu = [
        { label: multi ? "Copy selection" : "Copy cell", shortcut: "Ctrl+C", onSelect: copyRange },
        { label: "Copy row as TSV", onSelect: () => copyRow(overlay.r, "tsv") },
        { label: "Copy row as JSON", onSelect: () => copyRow(overlay.r, "json") },
        { label: "Copy column values", onSelect: () => copyColumn(col.src) },
        { type: "separator" },
        { label: "View value", disabled: !isExpandable(value, col.kind), onSelect: () => openOverlay("view", overlay.r, overlay.c, { x: overlay.x, y: overlay.y, w: 1, h: 1 }) },
        { label: "Filter to this value", disabled: value === null || value === undefined, onSelect: () => p.onFilterValue(col.src, value) },
      ];
    }
  }

  return (
    <>
      <div ref={scroller} role="grid" tabIndex={0} aria-label="Results" aria-rowcount={count + 1} aria-colcount={nCols + 1} aria-busy={p.busy}
        className="dg-scroller min-h-0 flex-1" style={{ ...(p.fit ? { height: HEAD_H + Math.max(count * ROW_H, count === 0 ? 176 : 0) + 14 } : null), containerType: "inline-size", opacity: p.busy ? 0.6 : 1 }}
        onMouseDown={onMouseDown} onMouseOver={onMouseOver} onDoubleClick={onDoubleClick} onContextMenu={onContextMenu} onKeyDown={onKeyDown}>
        <div role="row" className="dg-head" style={{ height: HEAD_H, width: L.total, minWidth: "100%" }}>
          <div role="columnheader" data-gutter className="dg-head-cell justify-end" style={{ width: L.gutter, left: 0 }} aria-label="Row number">#</div>
          {L.start.map(head)}
          <div aria-hidden style={{ flex: "none", width: padLeft }} />
          {L.center.slice(from, to).map(head)}
          <div aria-hidden style={{ flex: "1 0 auto", width: padRight }} />
          {L.end.map(head)}
        </div>
        <div style={{ position: "relative", height: rowV.getTotalSize(), width: L.total, minWidth: "100%" }}>
          {rowV.getVirtualItems().map((v) => {
            const inRange = multi && range && v.index >= range.r0 && v.index <= range.r1;
            return (
              <GridRow key={v.index} index={v.index} src={srcRow(v.index)} top={v.start - HEAD_H} at={at} layout={L} from={from} to={to} padLeft={padLeft} padRight={padRight}
                selFrom={inRange ? range.c0 : -1} selTo={inRange ? range.c1 : -2} focus={sel && v.index === sel.fr ? fc : -1} />
            );
          })}
          {count === 0 && <div className="sticky left-0 text-center" style={{ width: "100cqw" }}>{p.empty}</div>}
        </div>
      </div>
      {overlay && <div ref={anchor} aria-hidden style={{ position: "fixed", left: overlay.x, top: overlay.y, width: overlay.w, height: overlay.h, pointerEvents: "none" }} />}
      {overlay?.kind === "menu" && (
        <Popover anchorRef={anchor} open onClose={closeOverlay} className="min-w-[220px] py-1">
          <MenuList items={menu} onClose={closeOverlay} autoFocus />
        </Popover>
      )}
      {overlay?.kind === "view" && viewer && (
        <CellViewer anchorRef={anchor} open onClose={closeOverlay} column={viewer.column.name} type={viewer.column.type} text={viewer.text}
          onCopy={() => void copyText(viewer.text, "Value")} />
      )}
    </>
  );
}
