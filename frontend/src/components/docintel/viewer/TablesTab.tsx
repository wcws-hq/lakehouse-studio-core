// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useMemo, useState } from "react";
import { Download, Table2 } from "lucide-react";
import { Button, EmptyState, Select, Table, toast, type Column } from "@/components/shell";
import { ExportMenu } from "@/components/export/ExportMenu";
import { useCapabilities } from "@/components/shell/useCapabilities";
import { Segmented } from "@/components/ml/ui";
import { fetchText } from "../api";
import { CONFIDENCE_MEDIUM, LoadError, PaneSkeleton, cx, fmtPct } from "../ui";
import type { DocTable } from "../types";
import { useViewer } from "./context";
import { useResource } from "./data";
import { saveAs, tableFrame } from "./model";

type Records = { index: number; rows: Record<string, string>[] };

/** A table as the parser found it: real rows and columns with their spans and header rows. Clicking a cell marks it on the page. */
function TableGrid({ table, selectedCell, onCell }: { table: DocTable; selectedCell: number | null; onCell: (i: number) => void }) {
  const rows = useMemo(() => {
    const out: { cell: DocTable["cells"][number]; i: number }[][] = Array.from({ length: table.rows }, () => []);
    table.cells.forEach((cell, i) => { if (cell.row < table.rows) out[cell.row].push({ cell, i }); });
    for (const r of out) r.sort((a, b) => a.cell.col - b.cell.col);
    return out;
  }, [table]);
  return (
    <div className="overflow-auto rounded-lg border border-[var(--line)]">
      <table className="w-full border-collapse text-[13px]">
        {table.caption && <caption className="border-b border-[var(--line)] bg-[var(--surface-1)] px-3 py-2 text-left text-[12px] text-[var(--muted)]">{table.caption}</caption>}
        <tbody>
          {rows.map((cells, r) => (
            <tr key={r}>
              {cells.map(({ cell, i }) => {
                const head = cell.header || r < table.header_rows;
                const Tag = head ? "th" : "td";
                const low = cell.confidence != null && cell.confidence < CONFIDENCE_MEDIUM;
                return (
                  <Tag key={i} rowSpan={cell.row_span} colSpan={cell.col_span} scope={head ? (cell.col_span > 1 ? "colgroup" : "col") : undefined}
                    className={cx("border-b border-r border-[var(--divider)] p-0 text-left align-top last:border-r-0", head ? "bg-[var(--surface-3)] font-semibold text-[var(--muted)]" : "bg-[var(--bg)]", selectedCell === i && "bg-[var(--selected)]")}>
                    <button type="button" disabled={!cell.bbox} aria-pressed={selectedCell === i} onClick={() => onCell(i)}
                      title={[cell.bbox ? "Show on the page" : "No location on the page", cell.confidence != null ? `confidence ${fmtPct(cell.confidence)}` : ""].filter(Boolean).join(", ")}
                      className={cx("block min-h-8 w-full px-3 py-1.5 text-left", cell.bbox ? "cursor-pointer hover:bg-[var(--hover)]" : "cursor-default", low && "underline decoration-[var(--warn)] decoration-dotted underline-offset-4")}>
                      {cell.text || <span className="text-[var(--faint)]">&nbsp;</span>}
                    </button>
                  </Tag>
                );
              })}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/** The rows of one table as the API returns them: records keyed by column name, the shape the SQL functions give. Includes the server side CSV. */
function RecordsView({ documentId, index }: { documentId: string; index: number }) {
  const id = encodeURIComponent(documentId);
  const res = useResource<Records>(`/api/docintel/documents/${id}/tables/${index}`);
  const columns = useMemo<Column<Record<string, string>>[]>(
    () => Object.keys(res.data?.rows[0] ?? {}).map((k) => ({ key: k, header: k, cell: (r) => r[k], width: "160px" })),
    [res.data],
  );
  if (res.error && !res.data) return <LoadError compact title="The rows could not be loaded" message={res.error} onRetry={res.reload} />;
  if (!res.data) return <PaneSkeleton rows={5} />;
  return <Table columns={columns} rows={res.data.rows} rowKey={(_, i) => String(i)} minWidth={Math.max(360, columns.length * 160)} empty={<div className="px-3 py-6 text-[var(--muted)]">This table has a header and no rows.</div>} />;
}

export function TablesTab() {
  const { parsed, documentId, record, selection, selectTable, goToPage } = useViewer();
  const tables = useMemo(() => parsed.blocks.filter((b) => b.type === "table" && b.table), [parsed]);
  const [active, setActive] = useState(0);
  const [view, setView] = useState<"grid" | "records">("grid");
  const [busy, setBusy] = useState(false);
  const { resultsDownload } = useCapabilities();
  const shown = Math.min(selection?.kind === "table" ? selection.index : active, tables.length - 1);

  if (tables.length === 0) {
    return <EmptyState compact icon={<Table2 size={32} className="text-[var(--faint)]" />} title="No tables were found" description="The parser did not detect a table. Parsing with the layout strategy detects tables in scanned pages and presentations too; use Re-parse in the History tab." />;
  }
  const block = tables[shown];
  const table = block.table as DocTable;
  const base = record.filename.replace(/\.[^.]+$/, "") || "document";
  const pick = (i: number) => { setActive(i); selectTable(i); };
  const downloadCsv = async () => {
    setBusy(true);
    try {
      saveAs(`${base}-table-${shown + 1}.csv`, await fetchText(`/api/docintel/documents/${encodeURIComponent(documentId)}/tables/${shown}?format=csv`), "text/csv");
      toast.success("CSV downloaded");
    } catch (e) {
      toast.error(e);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="flex flex-wrap items-center gap-2 border-b border-[var(--divider)] px-3 py-2">
        <Select<string> aria-label="Table" value={String(shown)} onChange={(v) => pick(Number(v))} className="min-w-[200px]"
          options={tables.map((t, i) => ({ value: String(i), label: `Table ${i + 1}, page ${t.page}`, description: `${t.table?.rows ?? 0} rows x ${t.table?.cols ?? 0} columns` }))} />
        <Button size="sm" variant="ghost" onClick={() => { goToPage(block.page); selectTable(shown); }}>Show on page {block.page}</Button>
        <div className="ml-auto flex items-center gap-2">
          <Segmented value={view} onChange={setView} options={[{ value: "grid", label: "Grid" }, { value: "records", label: "Records" }]} />
          {view === "records" && resultsDownload && <Button size="sm" icon={<Download />} loading={busy} onClick={() => void downloadCsv()}>CSV</Button>}
          <ExportMenu frame={() => tableFrame(table)} fileName={`${base}-table-${shown + 1}`} subject={`table ${shown + 1}`} />
        </div>
      </div>
      <div className="min-h-0 flex-1 overflow-auto p-3">
        {view === "grid"
          ? <TableGrid table={table} selectedCell={selection?.kind === "table" && selection.index === shown ? selection.cell : null} onCell={(i) => selectTable(shown, i)} />
          : <RecordsView documentId={documentId} index={shown} />}
      </div>
    </div>
  );
}
