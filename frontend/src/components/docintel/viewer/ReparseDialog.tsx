// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { Button, Dialog, Field, Input, Select, toast } from "@/components/shell";
import { send } from "../api";
import { Notice } from "../ui";
import type { DocMeta, ParseOptions, ParseResult } from "../types";
import { useResource } from "./data";

const STRATEGIES: { value: ParseOptions["strategy"]; label: string; description: string }[] = [
  { value: "auto", label: "Automatic", description: "Reads the text layer, and uses OCR for pages that have none" },
  { value: "fast", label: "Fast", description: "Text layer only, no tables" },
  { value: "layout", label: "Layout", description: "Finds columns, tables and figures, no OCR" },
  { value: "ocr", label: "OCR", description: "Recognizes the text of every page, for scans" },
];

/** "1-3, 7" to [1, 2, 3, 7]. Empty means every page (null). */
function parsePages(text: string, pageCount: number | null): { pages: number[] | null; error: string | null } {
  const t = text.trim();
  if (!t) return { pages: null, error: null };
  const pages = new Set<number>();
  for (const part of t.split(",")) {
    const m = /^\s*(\d+)\s*(?:-\s*(\d+))?\s*$/.exec(part);
    if (!m) return { pages: null, error: `"${part.trim()}" is not a page or a range such as 2-5.` };
    const from = Number(m[1]);
    const to = m[2] ? Number(m[2]) : from;
    if (from < 1 || to < from) return { pages: null, error: `"${part.trim()}" is not a valid range.` };
    if (pageCount !== null && to > pageCount) return { pages: null, error: `The document has ${pageCount} pages.` };
    if (to - from > 5000) return { pages: null, error: "That range is too large." };
    for (let p = from; p <= to; p++) pages.add(p);
  }
  return { pages: [...pages].sort((a, b) => a - b), error: null };
}

/** Parses the document again with other options (strategy, OCR, languages, tables, pages), bypassing the cache. The text, boxes and page images are replaced. */
export function ReparseDialog({ documentId, projectId, pageCount, current, strategy, onClose, onDone }: {
  documentId: string; projectId: string; pageCount: number | null;
  /** The options the stored parse was made with (the parsed document's provenance). */
  current: Record<string, unknown>;
  /** Preselected strategy (the page without text offers OCR). */
  strategy?: ParseOptions["strategy"];
  onClose: () => void; onDone: () => void;
}) {
  const meta = useResource<DocMeta>("/api/docintel/meta");
  const [mode, setMode] = useState<ParseOptions["strategy"]>(strategy ?? (STRATEGIES.some((s) => s.value === current.strategy) ? (current.strategy as ParseOptions["strategy"]) : "auto"));
  const [ocr, setOcr] = useState(typeof current.ocr_engine === "string" ? current.ocr_engine : "auto");
  const [languages, setLanguages] = useState(Array.isArray(current.languages) ? (current.languages as string[]).join(", ") : "");
  const [tables, setTables] = useState(current.tables !== false);
  const [pages, setPages] = useState(Array.isArray(current.page_range) ? (current.page_range as number[]).join(", ") : "");
  const [busy, setBusy] = useState(false);
  const range = parsePages(pages, pageCount);
  const engines = (meta.data?.engines.ocr ?? []).filter((e) => e.available !== false);

  const run = async () => {
    setBusy(true);
    try {
      const options = {
        ...current, strategy: mode, ocr_engine: ocr, tables, reparse: true,
        languages: languages.split(",").map((l) => l.trim().toLowerCase()).filter(Boolean), page_range: range.pages,
      };
      await send<ParseResult>("POST", "/api/docintel/parse", { document_id: documentId, project_id: projectId, options, include_document: false });
      toast.success("The document was parsed again");
      onDone();
    } catch {
      setBusy(false); // the failure was shown as a toast; the dialog stays open for another try
    }
  };

  return (
    <Dialog title="Re-parse with other options" width={520} onClose={() => { if (!busy) onClose(); }}
      description="Reads the file again and replaces the stored text, boxes and page images."
      footer={<><Button onClick={onClose} disabled={busy}>Cancel</Button><Button variant="primary" loading={busy} disabled={range.error !== null} onClick={() => void run()}>Re-parse</Button></>}>
      <div className="flex flex-col gap-4">
        <Field label="Strategy">
          <Select<ParseOptions["strategy"]> aria-label="Strategy" value={mode} onChange={setMode} className="w-full" options={STRATEGIES.map((s) => ({ value: s.value, label: s.label, description: s.description }))} />
        </Field>
        <Field label="OCR engine" hint="Used for pages without a text layer, and for every page with the OCR strategy.">
          <Select<string> aria-label="OCR engine" value={ocr} onChange={setOcr} className="w-full" options={[{ value: "auto", label: "Automatic" }, ...engines.map((e) => ({ value: e.id, label: `${e.label} ${e.version}` }))]} />
        </Field>
        <Field label="OCR languages" hint="Two letter codes separated by commas, for example en, de. Leave empty to detect them.">
          <Input value={languages} onChange={(e) => setLanguages(e.target.value)} placeholder="en, de" wrapperClassName="w-full" />
        </Field>
        <Field label="Pages" hint={pageCount ? `Leave empty for all ${pageCount} pages, or give pages and ranges such as 1-3, 7.` : "Leave empty for all pages, or give pages and ranges such as 1-3, 7."} error={range.error}>
          <Input value={pages} onChange={(e) => setPages(e.target.value)} placeholder="All pages" invalid={range.error !== null} wrapperClassName="w-full" />
        </Field>
        <label className="flex cursor-pointer items-center gap-2 text-[13px]">
          <input type="checkbox" checked={tables} onChange={(e) => setTables(e.target.checked)} className="accent-[var(--accent)]" />
          Detect tables
        </label>
        <Notice tone="info">Results from before keep the boxes of the old parse. Re-run the document afterwards so extracted values point at the new text.</Notice>
      </div>
    </Dialog>
  );
}
