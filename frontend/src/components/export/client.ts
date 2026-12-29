// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { useEffect, useState } from "react";
import { API, api, responseError } from "@/app/lib";
import { toast } from "@/components/shell/toast";
import { safeFileName, toCsv, toJson, toTsv } from "@/components/grid/export";

/** Column of a table to download. `type` is the SQL type name when the source knows it; Excel and Parquet use it to type the cells. */
type ExportColumn = { name: string; type?: string };
export type ExportFrame = { columns: readonly ExportColumn[]; rows: readonly (readonly unknown[])[] };

export type ExportFormat = "csv" | "csv-bom" | "tsv" | "xlsx" | "json" | "parquet";

/** What the server needs to run a query again without the display limit. Same fields as /api/sql/execute. */
export type FullSource = {
  statement: string;
  engine?: string | null;
  /** Run on this SQL warehouse (its engine, permissions and query log) instead of the bare engine. */
  warehouseId?: string | null;
  schema?: string | null;
  params?: Record<string, object>;
};

/** Whether a statement starts like one that returns rows (the server makes the final call and refuses anything that writes). */
export function readsRows(statement: string): boolean {
  const body = statement.replace(/^(?:\s+|--[^\n]*(?:\n|$)|\/\*[\s\S]*?\*\/)+/, "");
  return body.startsWith("(") || /^(select|with|values|from|table|show|describe|desc|summarize|explain)\b/i.test(body);
}

type FormatMeta = { label: string; hint: string; ext: string; server: "csv" | "tsv" | "xlsx" | "json" | "parquet"; bom: boolean; mime: string };

export const FORMATS: Record<ExportFormat, FormatMeta> = {
  csv: { label: "CSV", hint: "Comma separated, UTF-8", ext: "csv", server: "csv", bom: false, mime: "text/csv" },
  "csv-bom": { label: "CSV for Excel", hint: "UTF-8 with byte order mark, keeps accents in Excel", ext: "csv", server: "csv", bom: true, mime: "text/csv" },
  tsv: { label: "TSV", hint: "Tab separated", ext: "tsv", server: "tsv", bom: false, mime: "text/tab-separated-values" },
  xlsx: { label: "Excel (.xlsx)", hint: "Typed columns, frozen header, filters", ext: "xlsx", server: "xlsx", bom: false, mime: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet" },
  json: { label: "JSON", hint: "One object per row", ext: "json", server: "json", bom: false, mime: "application/json" },
  parquet: { label: "Parquet", hint: "Columnar, typed", ext: "parquet", server: "parquet", bom: false, mime: "application/vnd.apache.parquet" },
};

export const FORMAT_ORDER: ExportFormat[] = ["csv", "csv-bom", "tsv", "xlsx", "json", "parquet"];

type ExportInfo = { formats: string[]; maxRows: number };
const DEFAULT_INFO: ExportInfo = { formats: ["csv", "tsv", "xlsx", "json"], maxRows: 1_000_000 };
let infoLoad: Promise<ExportInfo> | null = null;
let infoCache: ExportInfo | null = null;

function loadInfo(): Promise<ExportInfo> {
  infoLoad ??= api<{ formats: { id: string }[]; max_rows: number }>("/api/export/formats")
    .then((r) => (infoCache = { formats: r.formats.map((f) => f.id), maxRows: r.max_rows }))
    .catch(() => { infoLoad = null; return DEFAULT_INFO; });
  return infoLoad;
}

/** The formats this server can write (Parquet needs pyarrow) and the row cap of a full download. Loaded once per page. */
export function useExportInfo(): ExportInfo {
  const [info, setInfo] = useState<ExportInfo>(infoCache ?? DEFAULT_INFO);
  useEffect(() => {
    let alive = true;
    void loadInfo().then((i) => { if (alive) setInfo(i); });
    return () => { alive = false; };
  }, []);
  return info;
}

export function saveBlob(filename: string, blob: Blob): void {
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 10_000);
}

const count = (n: number) => `${n.toLocaleString()} ${n === 1 ? "row" : "rows"}`;

function megabytes(bytes: number): string {
  return bytes < 1024 * 1024 ? `${Math.max(1, Math.round(bytes / 1024))} KB` : `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

type Fetched = { blob: Blob; rows: number | null; truncated: boolean; maxRows: number | null };

/** POSTs a JSON body and reads the file answer, reporting bytes as they arrive. Failures arrive as JSON with a `detail` message. */
async function fetchFile(path: string, body: unknown, signal: AbortSignal | undefined, onBytes?: (received: number, total: number | null) => void): Promise<Fetched> {
  const res = await fetch(`${API}${path}`, { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(body), signal });
  if (!res.ok) throw await responseError(res);
  const total = Number(res.headers.get("content-length")) || null;
  const chunks: BlobPart[] = [];
  let received = 0;
  if (res.body) {
    const reader = res.body.getReader();
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      chunks.push(value as BlobPart);
      received += value.length;
      onBytes?.(received, total);
    }
  } else chunks.push(await res.blob());
  const rows = res.headers.get("x-export-rows");
  const maxRows = res.headers.get("x-export-max-rows");
  return { blob: new Blob(chunks, { type: res.headers.get("content-type") ?? undefined }), rows: rows === null ? null : Number(rows), truncated: res.headers.get("x-export-truncated") === "true", maxRows: maxRows === null ? null : Number(maxRows) };
}

function textOf(frame: ExportFrame, fmt: ExportFormat): string | null {
  if (fmt === "csv" || fmt === "csv-bom") return toCsv(frame);
  if (fmt === "tsv") return toTsv(frame);
  if (fmt === "json") return toJson(frame);
  return null;
}

/**
 * Downloads rows the page already holds. CSV, TSV and JSON are written here; Excel and Parquet are written by the server
 * (`/api/export/rows`), which only formats what it is sent, so a viewer role may use them too.
 */
export async function downloadDisplayed(frame: ExportFrame, fmt: ExportFormat, fileName: string): Promise<void> {
  const meta = FORMATS[fmt];
  const name = `${safeFileName(fileName)}.${meta.ext}`;
  const text = textOf(frame, fmt);
  if (text !== null) {
    saveBlob(name, new Blob([meta.bom ? "\ufeff" : "", text], { type: `${meta.mime};charset=utf-8` }));
    return;
  }
  const body = { columns: frame.columns, rows: frame.rows, format: meta.server, filename: name, sheet: safeFileName(fileName).slice(0, 31) };
  try {
    const { blob } = await toast.promise(fetchFile("/api/export/rows", body, undefined), { loading: `Preparing ${meta.label}`, success: `Downloaded ${name}`, error: (e) => (e as Error).message });
    saveBlob(name, blob);
  } catch { /* the toast above already told the user */ }
}

/**
 * Runs the query again on the server without the display limit and downloads the file. A toast shows rows fetched, then bytes
 * received, and can cancel: the server stops fetching at the next batch.
 */
export async function downloadFull(source: FullSource, fmt: ExportFormat, fileName: string, maxRows?: number): Promise<void> {
  const meta = FORMATS[fmt];
  const name = `${safeFileName(fileName)}.${meta.ext}`;
  const id = `x${crypto.randomUUID().replace(/-/g, "")}`;
  const toastId = `export-${id}`;
  const controller = new AbortController();
  let cancelled = false;
  const cancel = () => {
    cancelled = true;
    controller.abort();
    void api(`/api/export/jobs/${id}/cancel`, { method: "POST", quiet: true }).catch(() => undefined);
  };
  toast.loading(`Preparing ${name}`, { id: toastId, description: "Running the query without the row limit", action: { label: "Cancel", onClick: cancel } });
  const poll = setInterval(() => {
    void api<{ running: boolean; rows: number }>(`/api/export/jobs/${id}`, { quiet: true }).then((j) => {
      if (j.running && j.rows > 0 && !cancelled) toast.loading(`Preparing ${name}`, { id: toastId, description: `${count(j.rows)} fetched`, action: { label: "Cancel", onClick: cancel } });
    }).catch(() => undefined);
  }, 800);
  const body = {
    statement: source.statement, engine: source.engine ?? undefined, warehouse_id: source.warehouseId ?? undefined, schema_name: source.schema || undefined,
    params: source.params ?? {}, format: meta.server, bom: meta.bom, filename: name, max_rows: maxRows, sheet: safeFileName(fileName).slice(0, 31), export_id: id,
  };
  try {
    const out = await fetchFile("/api/export/query", body, controller.signal, (received, total) => {
      clearInterval(poll);
      toast.loading(`Downloading ${name}`, { id: toastId, description: total ? `${megabytes(received)} of ${megabytes(total)}` : megabytes(received), action: { label: "Cancel", onClick: cancel } });
    });
    saveBlob(name, out.blob);
    if (out.truncated) {
      toast.warning(`Downloaded the first ${count(out.rows ?? out.maxRows ?? 0)}`, { id: toastId, description: `The result has more rows than the ${(out.maxRows ?? 0).toLocaleString()} row export limit, so the file stops there.`, duration: Infinity });
    } else {
      toast.success(`Downloaded ${name}`, { id: toastId, description: out.rows === null ? undefined : count(out.rows) });
    }
  } catch (e) {
    if (cancelled || (e instanceof DOMException && e.name === "AbortError")) toast.dismiss(toastId);
    else toast.error(e instanceof Error ? e.message : String(e), { id: toastId });
  } finally {
    clearInterval(poll);
  }
}
