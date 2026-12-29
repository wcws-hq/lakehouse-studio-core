// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useMemo, type ReactNode } from "react";
import { ChevronDown, ClipboardCopy, Download, FileCode2, FileJson, FileSpreadsheet, FileText, Package, Table2, type LucideIcon } from "lucide-react";
import { Button, IconButton, IconTile, Menu, copyText, toast, type Hue, type MenuEntry } from "@/components/shell";
import { toMarkdown, toTsv } from "@/components/grid/export";
import { FORMATS, FORMAT_ORDER, downloadDisplayed, downloadFull, useExportInfo, type ExportFormat, type ExportFrame, type FullSource } from "./client";
import { useCapabilities } from "@/components/shell/useCapabilities";

type Props = {
  /** The rows on screen: filters, sort and hidden columns already applied. Called when a format is chosen, never while rendering.
   *  Leave it out where no rows are on screen (a query history entry): the menu then offers the full result only. */
  frame?: () => ExportFrame | null;
  /** Base of the downloaded file name, without extension. */
  fileName: string;
  /** Set when the statement behind the table is known: adds "Download full result", which runs it again without the row limit. */
  full?: FullSource | null;
  /** "icon" is a square icon button; "button" shows the word Download. */
  variant?: "icon" | "button";
  /** Names the table in the button's label, for a panel that holds several ("Table 2"). */
  subject?: string;
  disabled?: boolean;
  align?: "start" | "end";
};

/** Each format gets its own tile so the list scans by color as well as by name. */
const LOOK: Record<ExportFormat, { icon: LucideIcon; hue: Hue }> = {
  csv: { icon: FileText, hue: "cyan" },
  "csv-bom": { icon: FileText, hue: "cyan" },
  tsv: { icon: FileCode2, hue: "blue" },
  xlsx: { icon: FileSpreadsheet, hue: "emerald" },
  json: { icon: FileJson, hue: "amber" },
  parquet: { icon: Package, hue: "violet" },
};

/**
 * The one Download menu of every result table. "Displayed rows" writes what the grid shows right now (client side for CSV, TSV and JSON,
 * through the server for Excel and Parquet); "Full result" re-runs the statement on the server, without the display limit, through the
 * same governed path as the SQL editor, and streams the file with a cancellable progress toast.
 */
export function ExportMenu({ frame, fileName, full, variant = "icon", subject, disabled, align = "end" }: Props) {
  const info = useExportInfo();
  const { resultsDownload } = useCapabilities();
  const formats = useMemo(() => FORMAT_ORDER.filter((f) => info.formats.includes(FORMATS[f].server)), [info.formats]);

  const displayed = (fmt: ExportFormat) => {
    const f = frame?.();
    if (!f) { toast.info("There are no rows to download yet."); return; }
    void downloadDisplayed(f, fmt, fileName);
  };
  const copy = (kind: "tsv" | "markdown") => {
    const f = frame?.();
    if (!f) { toast.info("There are no rows to copy yet."); return; }
    void copyText(kind === "tsv" ? toTsv(f) : toMarkdown(f), kind === "tsv" ? "Table" : "Markdown table");
  };

  const formatItems = (run: (fmt: ExportFormat) => void): MenuEntry[] =>
    formats.map((f) => {
      const { icon: Glyph, hue } = LOOK[f];
      return { label: FORMATS[f].label, description: FORMATS[f].hint, icon: <IconTile icon={<Glyph />} hue={hue} size="sm" />, onSelect: () => run(f) };
    });
  const tile = (icon: ReactNode, hue: Hue) => <IconTile icon={icon} hue={hue} size="sm" />;

  const downloads: MenuEntry[] = !resultsDownload ? []
    : !frame && full
    ? [{ type: "label", label: "Download full result" }, ...formatItems((f) => void downloadFull(full, f, fileName))]
    : full
    ? [
      { label: "Download displayed rows", description: "The table as shown, filters and sort kept", icon: tile(<Table2 />, "blue"), items: formatItems(displayed) },
      { label: "Download full result", description: `Runs the query again, up to ${info.maxRows.toLocaleString()} rows`, icon: tile(<Download />, "violet"), items: formatItems((f) => void downloadFull(full, f, fileName)) },
    ]
    : [{ type: "label", label: "Download displayed rows" }, ...formatItems(displayed)];
  const entries = [...downloads];
  if (frame) {
    if (downloads.length > 0) entries.push({ type: "separator" });
    entries.push(
      { label: "Copy to clipboard", description: "Tab separated, pastes into a spreadsheet", icon: tile(<ClipboardCopy />, "cyan"), onSelect: () => copy("tsv") },
      { label: "Copy as Markdown", icon: tile(<ClipboardCopy />, "amber"), onSelect: () => copy("markdown") });
  }
  if (entries.length === 0) return null; // downloads are off and there is nothing on screen to copy

  const label = !resultsDownload ? "Copy results" : subject ? `Download ${subject}` : "Download results";
  const TriggerIcon = resultsDownload ? Download : ClipboardCopy;
  const trigger: ReactNode = variant === "icon"
    ? <IconButton label={label} icon={<TriggerIcon />} size="sm" disabled={disabled} />
    : <Button size="sm" variant="ghost" icon={<TriggerIcon />} iconRight={<ChevronDown />} disabled={disabled} aria-label={label}>{resultsDownload ? "Download" : "Copy"}</Button>;
  return <Menu align={align} items={entries} trigger={trigger} disabled={disabled} width={full ? 320 : 280} />;
}
