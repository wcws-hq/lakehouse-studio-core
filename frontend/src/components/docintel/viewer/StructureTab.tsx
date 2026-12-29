// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useMemo, useRef, useState } from "react";
import { useVirtualizer } from "@tanstack/react-virtual";
import { Captions, ChevronDown, ChevronRight, Code, Heading, Image as ImageGlyph, List, PanelBottom, PanelTop, Pilcrow, Shapes, ShieldAlert, Sigma, Table2, type LucideIcon } from "lucide-react";
import { Badge, EmptyState, SearchInput, cx } from "@/components/shell";
import { ConfidenceBar, LoadError, Notice, fmtNum } from "../ui";
import type { Block, BlockType, ParsedDocument, PiiReport } from "../types";
import { useViewer } from "./context";
import { useResource } from "./data";
import { BLOCK_LABEL, snippet } from "./model";

const ROW_H = 32;
const ICON: Record<BlockType, LucideIcon> = {
  paragraph: Pilcrow, heading: Heading, list: List, table: Table2, figure: ImageGlyph, formula: Sigma, header: PanelTop, footer: PanelBottom, caption: Captions, code: Code, other: Shapes,
};

type Row =
  | { kind: "page"; page: number; blocks: number; source: string }
  | { kind: "block"; block: Block; depth: number; children: number; collapsed: boolean };

/** What a block row says: its text, or for tables and figures their caption or size. */
function blockText(b: Block): string {
  if (b.type === "table" && b.table) return b.table.caption ? `${b.table.caption} (${b.table.rows} x ${b.table.cols})` : `Table, ${b.table.rows} rows x ${b.table.cols} columns`;
  if (b.type === "figure") return b.figure?.caption ?? b.figure?.description ?? "Figure";
  if (b.type === "list" && b.items?.length) return b.items.join(", ");
  return b.text || BLOCK_LABEL[b.type];
}

/**
 * Reading-order rows: each page, then its blocks. A heading owns the blocks after it until the next heading of the same or a higher level, so the
 * outline can be folded. A search drops the nesting and lists the matches under their pages.
 */
function buildRows(doc: ParsedDocument, collapsed: ReadonlySet<string>, query: string): Row[] {
  const byPage = new Map<number, Block[]>();
  for (const b of [...doc.blocks].sort((a, c) => a.order - c.order)) {
    const list = byPage.get(b.page);
    if (list) list.push(b);
    else byPage.set(b.page, [b]);
  }
  const needle = query.trim().toLowerCase();
  const rows: Row[] = [];
  for (const p of doc.pages) {
    const blocks = byPage.get(p.number) ?? [];
    if (needle) {
      const hits = blocks.filter((b) => `${blockText(b)} ${BLOCK_LABEL[b.type]}`.toLowerCase().includes(needle));
      if (hits.length === 0) continue;
      rows.push({ kind: "page", page: p.number, blocks: hits.length, source: p.text_source });
      for (const b of hits) rows.push({ kind: "block", block: b, depth: 0, children: 0, collapsed: false });
      continue;
    }
    rows.push({ kind: "page", page: p.number, blocks: blocks.length, source: p.text_source });
    const stack: { level: number; id: string }[] = [];
    const entries: { block: Block; depth: number; owners: string[] }[] = [];
    const counts = new Map<string, number>();
    for (const b of blocks) {
      if (b.type === "heading") {
        const level = b.level ?? 1;
        while (stack.length && stack[stack.length - 1].level >= level) stack.pop();
      }
      const owners = stack.map((s) => s.id);
      for (const id of owners) counts.set(id, (counts.get(id) ?? 0) + 1);
      entries.push({ block: b, depth: stack.length, owners });
      if (b.type === "heading") stack.push({ level: b.level ?? 1, id: b.id });
    }
    for (const e of entries) {
      if (e.owners.some((id) => collapsed.has(id))) continue;
      rows.push({ kind: "block", block: e.block, depth: e.depth, children: counts.get(e.block.id) ?? 0, collapsed: collapsed.has(e.block.id) });
    }
  }
  return rows;
}

/** The structure of the parsed document: pages and blocks in reading order, a click jumps to the block on the page, search, and optionally where personal data was found. */
export function StructureTab() {
  const { parsed, documentId, selection, page, selectBlock, goToPage } = useViewer();
  const [query, setQuery] = useState("");
  const [collapsed, setCollapsed] = useState<ReadonlySet<string>>(() => new Set());
  const [showPii, setShowPii] = useState(false);
  const scroller = useRef<HTMLDivElement>(null);
  const pii = useResource<PiiReport>(showPii ? `/api/docintel/documents/${encodeURIComponent(documentId)}/pii` : null);

  const rows = useMemo(() => buildRows(parsed, collapsed, query), [parsed, collapsed, query]);
  // eslint-disable-next-line react-hooks/incompatible-library -- TanStack Virtual returns unmemoizable functions; React Compiler skipping this component is intended
  const list = useVirtualizer({ count: rows.length, getScrollElement: () => scroller.current, estimateSize: () => ROW_H, overscan: 12, initialRect: { width: 400, height: 600 } });
  const selectedBlock = selection?.kind === "block" ? selection.id : null;
  const selectedIndex = selectedBlock ? rows.findIndex((r) => r.kind === "block" && r.block.id === selectedBlock) : -1;
  useEffect(() => { if (selectedIndex >= 0) list.scrollToIndex(selectedIndex, { align: "auto" }); }, [selectedIndex]); // eslint-disable-line react-hooks/exhaustive-deps -- `list` is a new object every render; the row index is the trigger

  const toggle = (id: string) => setCollapsed((s) => { const n = new Set(s); if (n.has(id)) n.delete(id); else n.add(id); return n; });
  const findings = pii.data?.pages ?? null;

  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="flex flex-wrap items-center gap-2 border-b border-[var(--divider)] px-3 py-2">
        <SearchInput value={query} onValueChange={setQuery} placeholder="Search blocks" aria-label="Search blocks" wrapperClassName="min-w-0 flex-1" />
        <button type="button" aria-pressed={showPii} onClick={() => setShowPii((v) => !v)}
          className={cx("inline-flex h-8 cursor-pointer items-center gap-1.5 rounded-md border px-2.5 text-[12px] font-medium",
            showPii ? "border-[var(--accent-line)] bg-[var(--accent-bg)] text-[var(--accent-text)]" : "border-[var(--control-border)] text-[var(--muted)] hover:bg-[var(--hover)] hover:text-[var(--text)]")}>
          <ShieldAlert size={14} aria-hidden />
          Personal data
        </button>
      </div>
      {showPii && (
        <div className="border-b border-[var(--divider)] px-3 py-2 text-[12px]">
          {pii.error && !pii.data ? <LoadError compact title="Personal data could not be scanned" message={pii.error} onRetry={pii.reload} />
            : !pii.data ? <span className="text-[var(--muted)]" role="status">Scanning the text for personal data...</span>
            : pii.data.total === 0 ? <span className="text-[var(--muted)]">No personal data was found in the text of this document.</span>
            : (
              <div className="flex flex-col gap-1.5">
                <div className="flex flex-wrap items-center gap-1.5">
                  <span className="font-medium">{fmtNum(pii.data.total)} findings</span>
                  {pii.data.entities.map((e) => <Badge key={e.entity} tone="warn">{e.entity} {e.count}</Badge>)}
                </div>
                {pii.data.redacted && <Notice tone="info">The stored text was redacted when it was parsed, so the counts cover what remains.</Notice>}
              </div>
            )}
        </div>
      )}
      <div ref={scroller} className="min-h-0 flex-1 overflow-auto" role="region" aria-label="Document structure">
        {rows.length === 0 ? (
          <EmptyState compact art="search" title={query ? "No block matches" : "No blocks were found"} description={query ? "Try a different word." : "The parser found no text on these pages."} />
        ) : (
          <ul className="relative m-0 list-none p-0" style={{ height: list.getTotalSize() }}>
            {list.getVirtualItems().map((v) => {
              const row = rows[v.index];
              const pos = { top: v.start, height: ROW_H };
              if (row.kind === "page") {
                const count = findings?.[String(row.page)];
                return (
                  <li key={`p${row.page}`} className="absolute inset-x-0" style={pos}>
                    <button type="button" onClick={() => goToPage(row.page)} aria-current={row.page === page ? "page" : undefined}
                      className={cx("flex h-full w-full cursor-pointer items-center gap-2 border-b border-[var(--divider)] bg-[var(--surface-1)] px-3 text-left text-[12px]", row.page === page && "bg-[var(--selected)]")}>
                      <span className="font-semibold">Page {row.page}</span>
                      <span className="text-[var(--muted)]">{row.blocks} {row.blocks === 1 ? "block" : "blocks"}</span>
                      {row.source === "ocr" && <Badge tone="info">OCR</Badge>}
                      {row.source === "none" && <Badge tone="warn">No text</Badge>}
                      {showPii && count != null && count > 0 && <Badge tone="warn" icon={<ShieldAlert />}>{count} personal data</Badge>}
                    </button>
                  </li>
                );
              }
              const b = row.block;
              const Glyph = ICON[b.type];
              const on = b.id === selectedBlock;
              return (
                <li key={b.id} className="absolute inset-x-0 flex items-center" style={pos}>
                  <span className="flex h-full shrink-0 items-center" style={{ paddingLeft: 8 + row.depth * 14 }}>
                    {row.children > 0 ? (
                      <button type="button" aria-label={`${row.collapsed ? "Expand" : "Collapse"} ${snippet(b.text, 40)}`} aria-expanded={!row.collapsed} onClick={() => toggle(b.id)}
                        className="flex size-5 cursor-pointer items-center justify-center rounded text-[var(--muted)] hover:bg-[var(--hover)]">
                        {row.collapsed ? <ChevronRight size={14} /> : <ChevronDown size={14} />}
                      </button>
                    ) : <span className="size-5" />}
                  </span>
                  <button type="button" aria-pressed={on} onClick={() => selectBlock(b.id)} title={`${BLOCK_LABEL[b.type]}: ${snippet(blockText(b), 200)}`}
                    className={cx("flex h-full min-w-0 flex-1 cursor-pointer items-center gap-2 pr-3 text-left text-[13px] hover:bg-[var(--hover)]", on && "bg-[var(--selected)] shadow-[inset_2px_0_0_var(--accent)]")}>
                    <Glyph size={14} className="shrink-0 text-[var(--muted)]" aria-hidden />
                    <span className={cx("min-w-0 flex-1 truncate", b.type === "heading" && "font-semibold")}>{snippet(blockText(b), 160)}</span>
                    {query && <span className="shrink-0 text-[11px] text-[var(--faint)]">p. {b.page}</span>}
                    {b.confidence != null && <span className="shrink-0"><ConfidenceBar value={b.confidence} compact label="Text confidence" /></span>}
                  </button>
                </li>
              );
            })}
          </ul>
        )}
      </div>
    </div>
  );
}
