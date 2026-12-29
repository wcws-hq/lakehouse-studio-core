// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Fragment, useEffect, useMemo, useRef, type HTMLAttributes, type KeyboardEvent, type MouseEvent, type ReactNode } from "react";
import { cx } from "@/components/shell";
import type { Block, DocPage, ParsedDocument } from "../types";
import type { Mark, Selection } from "./model";
import { isMarkSelected } from "./model";
import type { RevealRequest } from "./PageCanvas";

const reducedMotion = () => window.matchMedia("(prefers-reduced-motion: reduce)").matches;

type Segment = { text: string; mark?: Mark };

/** The first place `quote` occurs in `text`, ignoring case and the kind of whitespace; null when it does not occur. */
function findQuote(text: string, quote: string): [number, number] | null {
  const q = quote.trim();
  if (!q) return null;
  const pattern = q.split(/\s+/).map((w) => w.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join("\\s+");
  const m = new RegExp(pattern, "i").exec(text);
  return m ? [m.index, m.index + m[0].length] : null;
}

/** `text` cut into plain and marked runs. A mark that overlaps one already placed is dropped; the selected marks are placed first. */
function segments(text: string, marks: Mark[], selected: (m: Mark) => boolean): Segment[] {
  const found: { start: number; end: number; mark: Mark }[] = [];
  const ordered = [...marks].sort((a, b) => Number(selected(b)) - Number(selected(a)));
  for (const mark of ordered) {
    const at = findQuote(text, mark.quote);
    if (at && !found.some((f) => at[0] < f.end && at[1] > f.start)) found.push({ start: at[0], end: at[1], mark });
  }
  found.sort((a, b) => a.start - b.start);
  const out: Segment[] = [];
  let cursor = 0;
  for (const f of found) {
    if (f.start > cursor) out.push({ text: text.slice(cursor, f.start) });
    out.push({ text: text.slice(f.start, f.end), mark: f.mark });
    cursor = f.end;
  }
  if (cursor < text.length) out.push({ text: text.slice(cursor) });
  return out;
}

type FlowProps = {
  doc: ParsedDocument; page: DocPage;
  /** The marks of this page that are shown (the fields layer is on, or the mark is selected). */
  marks: Mark[];
  selection: Selection | null;
  /** The block the Structure or Tables tab selected, and the cell of a table. */
  selectedBlock: string | null; selectedCell: number | null;
  scale: number; reveal: RevealRequest | null;
  onMark: (m: Mark) => void; onCell: (table: number, cell: number) => void; onClear: () => void;
};

/**
 * One page of a document that has no page image and no coordinates (Word, HTML, Markdown, spreadsheets, e-mail, plain text): its blocks in reading
 * order as text and tables. Cited passages are marked in place, found by block and quote, and behave like the boxes over a page image.
 */
export function FlowPage({ doc, page, marks, selection, selectedBlock, selectedCell, scale, reveal, onMark, onCell, onClear }: FlowProps) {
  const scroller = useRef<HTMLDivElement>(null);
  const seenReveal = useRef(0);
  const blocks = useMemo(() => doc.blocks.filter((b) => b.page === page.number).sort((a, b) => a.order - b.order), [doc.blocks, page.number]);
  const tableIndex = useMemo(() => {
    const ids = doc.blocks.filter((b) => b.type === "table" && b.table).map((b) => b.id);
    return (id: string) => ids.indexOf(id);
  }, [doc.blocks]);
  const selected = (m: Mark) => isMarkSelected(m, selection);

  // A mark belongs to the block it cites; one without a block is placed by its quote in the first block that holds it.
  const byBlock = useMemo(() => {
    const map = new Map<string, Mark[]>();
    for (const m of marks) {
      const owner = m.blockId && blocks.some((b) => b.id === m.blockId) ? m.blockId : (blocks.find((b) => findQuote(b.type === "list" ? (b.items ?? []).join("\n") : b.text, m.quote))?.id ?? null);
      if (!owner) continue;
      map.set(owner, [...(map.get(owner) ?? []), m]);
    }
    return map;
  }, [marks, blocks]);

  useEffect(() => {
    if (!reveal || reveal.nonce === seenReveal.current) return;
    seenReveal.current = reveal.nonce;
    const root = scroller.current;
    const flow = reveal.flow;
    if (!root || !flow) return;
    const el = (flow.mark ? root.querySelector<HTMLElement>(`[data-mark-id="${CSS.escape(flow.mark)}"]`) : null) ?? (flow.block ? root.querySelector<HTMLElement>(`[data-block-id="${CSS.escape(flow.block)}"]`) : null);
    if (!el) return;
    el.scrollIntoView({ block: "center", behavior: reducedMotion() ? "auto" : "smooth" });
    if (!reducedMotion()) el.animate([{ opacity: 0.3 }, { opacity: 1 }, { opacity: 0.3 }, { opacity: 1 }], { duration: 700 });
  }, [reveal, page.number]);

  const markNode = (seg: Segment, key: string): ReactNode => {
    const m = seg.mark;
    if (!m) return <Fragment key={key}>{seg.text}</Fragment>;
    const on = selected(m);
    return (
      <span key={key} role="button" tabIndex={0} data-mark-id={m.id} aria-label={m.name} aria-pressed={on} title={m.chip}
        onClick={(e) => { e.stopPropagation(); onMark(m); }}
        onKeyDown={(e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); e.stopPropagation(); onMark(m); } }}
        className="group relative cursor-pointer rounded-[2px] outline-offset-2 focus-visible:outline-2 focus-visible:outline-[var(--focus)]"
        style={{ background: `color-mix(in srgb, ${m.color} ${on ? 30 : 16}%, transparent)`, boxShadow: `inset 0 -2px 0 ${m.color}${on ? `, 0 0 0 3px color-mix(in srgb, ${m.color} 40%, transparent)` : ""}` }}>
        {seg.text}
        <span aria-hidden className={cx("pointer-events-none absolute bottom-full left-0 mb-px max-w-[220px] truncate rounded-sm px-1 text-[11px] font-medium leading-4 group-hover:block", on ? "block" : "hidden")}
          style={{ background: m.color, color: "var(--accent-fg)" }}>
          {m.chip}
        </span>
      </span>
    );
  };
  const rich = (text: string, list: Mark[] | undefined, key: string): ReactNode => (list && list.length > 0 ? segments(text, list, selected).map((s, i) => markNode(s, `${key}:${i}`)) : text);

  const renderBlock = (b: Block): ReactNode => {
    const list = byBlock.get(b.id);
    const ring = b.id === selectedBlock;
    const common = { "data-block-id": b.id, className: cx("rounded-[3px]", ring && "bg-[var(--selected)] shadow-[0_0_0_4px_var(--selected)]") };
    if (b.type === "table" && b.table) {
      const t = b.table;
      const index = tableIndex(b.id);
      const tableMarks = list ?? [];
      return (
        <div key={b.id} {...common} className={cx(common.className, "my-3 overflow-x-auto")}>
          {t.caption && <div className="mb-1 text-[0.85em] text-[var(--muted)]">{t.caption}</div>}
          <table className="w-full border-collapse text-left">
            <tbody>
              {Array.from({ length: t.rows }, (_, r) => (
                <tr key={r}>
                  {t.cells.map((c, i) => ({ c, i })).filter(({ c }) => c.row === r).sort((a, z) => a.c.col - z.c.col).map(({ c, i }) => {
                    const header = c.header || r < t.header_rows;
                    const Cell = header ? "th" : "td";
                    const hit = tableMarks.filter((m) => findQuote(c.text, m.quote));
                    const on = selectedBlock === b.id && selectedCell === i;
                    return (
                      <Cell key={i} rowSpan={c.row_span > 1 ? c.row_span : undefined} colSpan={c.col_span > 1 ? c.col_span : undefined}
                        onClick={(e) => { e.stopPropagation(); onCell(index, i); }}
                        className={cx("cursor-pointer border border-[var(--line)] px-2 py-1 align-top hover:bg-[var(--hover)]", header && "bg-[var(--surface-2)] font-semibold", on && "bg-[var(--selected)] outline outline-2 -outline-offset-2 outline-[var(--accent)]")}>
                        {rich(c.text, hit, `${b.id}:c${i}`)}
                      </Cell>
                    );
                  })}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      );
    }
    if (b.type === "list") {
      const items = b.items ?? [];
      const Tag = b.ordered ? "ol" : "ul";
      return (
        <Tag key={b.id} {...common} className={cx(common.className, "my-2 pl-6", b.ordered ? "list-decimal" : "list-disc")}>
          {items.map((it, i) => <li key={i} className="my-0.5">{rich(it, list?.filter((m) => findQuote(it, m.quote)), `${b.id}:i${i}`)}</li>)}
        </Tag>
      );
    }
    if (b.type === "figure") {
      const text = b.figure?.caption ?? b.figure?.description ?? b.text;
      return <div key={b.id} {...common} className={cx(common.className, "my-3 border border-dashed border-[var(--line)] px-3 py-2 text-[0.9em] text-[var(--muted)]")}>Figure{text ? `: ${text}` : ""}</div>;
    }
    // A quote that is (nearly) the whole block, or that cannot be found in it, marks the block itself; shorter quotes are marked inside the text.
    const whole = (list ?? []).filter((m) => { const at = findQuote(b.text, m.quote); return !at || at[1] - at[0] >= 0.8 * b.text.length; });
    const lead = whole.find(selected) ?? whole[0];
    const body = rich(b.text, list?.filter((m) => !whole.includes(m)), b.id);
    const own: HTMLAttributes<HTMLElement> & { "data-mark-id"?: string } = lead ? {
      "data-mark-id": lead.id, role: "button", tabIndex: 0, "aria-label": lead.name, "aria-pressed": selected(lead), title: lead.chip,
      onClick: (e: MouseEvent<HTMLElement>) => { e.stopPropagation(); onMark(lead); },
      onKeyDown: (e: KeyboardEvent<HTMLElement>) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); e.stopPropagation(); onMark(lead); } },
      style: { boxShadow: `inset 3px 0 0 ${lead.color}`, background: `color-mix(in srgb, ${lead.color} ${selected(lead) ? 22 : 10}%, transparent)`, paddingLeft: 8 },
    } : {};
    const cls = cx(common.className, lead && "cursor-pointer");
    if (b.type === "heading") {
      const level = Math.min(Math.max(b.level ?? 1, 1), 4);
      const size = ["1.5em", "1.25em", "1.1em", "1em"][level - 1];
      return <h3 key={b.id} {...common} {...own} className={cx(cls, "mb-1 mt-4 font-semibold leading-snug")} style={{ fontSize: size, ...own.style }}>{body}</h3>;
    }
    if (b.type === "code" || b.type === "formula") return <pre key={b.id} {...common} {...own} className={cx(cls, "my-2 overflow-x-auto bg-[var(--surface-2)] px-3 py-2 font-mono text-[0.9em]")}>{body}</pre>;
    if (b.type === "header" || b.type === "footer" || b.type === "caption") return <p key={b.id} {...common} {...own} className={cx(cls, "my-1 text-[0.85em] text-[var(--muted)]", b.type === "caption" && "italic")}>{body}</p>;
    return <p key={b.id} {...common} {...own} className={cx(cls, "my-2 whitespace-pre-wrap leading-relaxed")}>{body}</p>;
  };

  return (
    <div ref={scroller} role="document" aria-label={`Page ${page.number} of ${doc.filename}`} tabIndex={0} onClick={onClear}
      className="min-w-0 flex-1 overflow-auto bg-[var(--surface-3)] outline-offset-[-2px] [scrollbar-gutter:stable] focus-visible:outline-2 focus-visible:outline-[var(--focus)]">
      <article className="mx-auto my-4 max-w-[820px] rounded-md border border-[var(--line)] bg-[var(--surface-1)] px-8 py-6 text-[var(--text)] shadow-[var(--shadow-card)]" style={{ fontSize: 14 * scale }}>
        {page.name && <div className="mb-3 text-[0.8em] font-medium uppercase tracking-wide text-[var(--muted)]">{page.name}</div>}
        {blocks.length === 0 ? <p className="text-[var(--muted)]">This page has no text.</p> : blocks.map(renderBlock)}
      </article>
    </div>
  );
}
