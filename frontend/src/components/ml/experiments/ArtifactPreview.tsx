// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useState, type ReactNode } from "react";
import { Download } from "lucide-react";
import { responseError } from "@/app/lib";
import { Skeleton, buttonClass } from "@/components/shell";
import { CodeBlock } from "@/components/ml/ui";
import { ErrorState } from "./parts";
import { artifactUrl } from "./types";

export type Selected = { modelId: string | null; path: string; size: number | null };

const IMAGE_EXT = new Set(["png", "jpg", "jpeg", "gif", "webp"]);
const TEXT_EXT = new Set(["txt", "md", "log", "csv", "tsv", "json", "jsonl", "yaml", "yml", "py", "sql", "xml", "html", "htm", "svg", "toml", "ini", "cfg", "conf", "env", "sh", "ipynb", "requirements", "lock", "mlmodel"]);
const TEXT_NAMES = new Set(["MLmodel", "requirements.txt", "conda.yaml", "python_env.yaml", "MLproject"]);
const MAX_PREVIEW_BYTES = 2 * 1024 * 1024;
const MAX_TABLE_ROWS = 200;

const extOf = (name: string) => (name.includes(".") ? name.split(".").pop()!.toLowerCase() : "");

function fmtBytes(n: number | null): string {
  if (n == null) return "unknown size";
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  return `${(n / 1024 / 1024).toFixed(1)} MB`;
}

/** Minimal RFC 4180 parser: quoted fields, doubled quotes and embedded newlines. */
function parseDelimited(text: string, delimiter: string): string[][] {
  const rows: string[][] = [];
  let row: string[] = [];
  let field = "";
  let quoted = false;
  for (let i = 0; i < text.length; i++) {
    const c = text[i];
    if (quoted) {
      if (c === '"' && text[i + 1] === '"') { field += '"'; i++; }
      else if (c === '"') quoted = false;
      else field += c;
    } else if (c === '"') quoted = true;
    else if (c === delimiter) { row.push(field); field = ""; }
    else if (c === "\n" || c === "\r") {
      if (c === "\r" && text[i + 1] === "\n") i++;
      row.push(field); field = "";
      rows.push(row); row = [];
    } else field += c;
  }
  if (field !== "" || row.length) { row.push(field); rows.push(row); }
  return rows;
}

/**
 * Preview of one run artifact. Everything is rendered as text or as a raster image: the API serves text as text/plain
 * (so HTML and SVG artifacts never run) and only png, jpeg, gif and webp as images.
 */
export function ArtifactPreview({ runId, file }: { runId: string; file: Selected }) {
  const name = file.path.split("/").pop() ?? file.path;
  const ext = extOf(name);
  const url = artifactUrl(runId, file.path, file.modelId);
  const download = artifactUrl(runId, file.path, file.modelId, true);
  const isImage = IMAGE_EXT.has(ext);
  const isText = TEXT_NAMES.has(name) || TEXT_EXT.has(ext);
  const tooBig = file.size != null && file.size > MAX_PREVIEW_BYTES;
  const [text, setText] = useState<{ key: string; body: string } | null>(null);
  const [error, setError] = useState<{ key: string; message: string } | null>(null);
  const key = `${file.modelId}:${file.path}`;
  const fetchText = isText && !tooBig;

  useEffect(() => {
    if (!fetchText) return;
    let alive = true;
    fetch(url)
      .then(async (r) => {
        if (!r.ok) throw await responseError(r);
        return r.text();
      })
      .then((body) => { if (alive) setText({ key, body }); })
      .catch((e: Error) => { if (alive) setError({ key, message: e.message }); });
    return () => { alive = false; };
  }, [fetchText, url, key]);

  let body: ReactNode;
  if (isImage && !tooBig) {
    // A light matte under the image: plots with a transparent background are drawn for white paper.
    // eslint-disable-next-line @next/next/no-img-element
    body = <img src={url} alt={name} className="max-h-[560px] max-w-full rounded-lg border border-[var(--line)] bg-white" />;
  } else if (!fetchText) {
    body = <div className="text-[var(--muted)]">{tooBig ? "This file is larger than 2 MB, so it is not previewed." : "This file type cannot be previewed."} Size: {fmtBytes(file.size)}.</div>;
  } else if (error?.key === key) {
    body = <ErrorState compact title="Could not load the preview" message={error.message} />;
  } else if (text?.key !== key) {
    body = <div role="status" aria-label="Loading preview" className="space-y-2"><Skeleton className="h-3 w-full" /><Skeleton className="h-3 w-4/5" /><Skeleton className="h-3 w-3/5" /></div>;
  } else if (ext === "csv" || ext === "tsv") {
    body = <DelimitedTable text={text.body} delimiter={ext === "tsv" ? "\t" : ","} />;
  } else if (ext === "json") {
    body = <CodeBlock maxHeight={520}>{prettyJson(text.body)}</CodeBlock>;
  } else {
    body = <CodeBlock maxHeight={520}>{text.body}</CodeBlock>;
  }

  return (
    <div>
      <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
        <div className="min-w-0">
          <div className="truncate font-semibold" title={file.path}>{name}</div>
          <div className="mono truncate text-xs text-[var(--muted)]">{file.path} ({fmtBytes(file.size)})</div>
        </div>
        <a href={download} download className={buttonClass("default")}><Download size={14} />Download</a>
      </div>
      {body}
    </div>
  );
}

function prettyJson(text: string): string {
  try { return JSON.stringify(JSON.parse(text), null, 2); } catch { return text; }
}

function DelimitedTable({ text, delimiter }: { text: string; delimiter: string }) {
  const rows = parseDelimited(text, delimiter);
  if (rows.length === 0) return <div className="text-[var(--muted)]">This file is empty.</div>;
  const [head, ...rest] = rows;
  return (
    <div>
      <div className="max-h-[520px] overflow-auto rounded-lg border border-[var(--line)]">
        <table className="w-full border-separate border-spacing-0 text-xs">
          <thead><tr>{head.map((h, i) => <th key={i} className="sticky top-0 whitespace-nowrap border-b border-[var(--line)] bg-[var(--raised)] px-3 py-2 text-left font-semibold text-[var(--muted)]">{h}</th>)}</tr></thead>
          <tbody>{rest.slice(0, MAX_TABLE_ROWS).map((r, i) => <tr key={i} className="hover:bg-[var(--hover)]">{r.map((c, j) => <td key={j} className="whitespace-nowrap border-b border-[var(--divider)] px-3 py-1.5">{c}</td>)}</tr>)}</tbody>
        </table>
      </div>
      {rest.length > MAX_TABLE_ROWS && <div className="mt-2 text-xs text-[var(--muted)]">Showing the first {MAX_TABLE_ROWS} of {rest.length} rows. Download the file for the rest.</div>}
    </div>
  );
}
