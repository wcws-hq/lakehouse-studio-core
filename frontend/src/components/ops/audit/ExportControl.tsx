// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Download } from "lucide-react";
import { useState } from "react";
import { API, ApiError, responseError } from "@/app/lib";
import { saveBlob } from "@/components/export";
import { Button, Dialog, Field, Input, Menu, Select, toast } from "@/components/shell";
import type { AuditFilters, ExportFormat } from "./types";

const FORMAT_LABEL: Record<ExportFormat, string> = { csv: "CSV", ndjson: "NDJSON" };

const OUTCOMES = [
  { value: "", label: "Any outcome" },
  { value: "success", label: "Success" },
  { value: "failed", label: "Failed" },
  { value: "denied", label: "Denied" },
];

async function download(format: ExportFormat, params: URLSearchParams): Promise<void> {
  params.set("format", format);
  const res = await fetch(`${API}/api/settings/audit/export?${params}`, { credentials: "include" });
  if (!res.ok) throw await responseError(res);
  // The server names the file (audit-<time>.csv) in Content-Disposition.
  const name = /filename="([^"]+)"/.exec(res.headers.get("content-disposition") ?? "")?.[1] ?? `audit.${format}`;
  saveBlob(name, await res.blob());
  const rows = Number(res.headers.get("x-export-rows") ?? 0);
  toast.success(`Exported ${rows.toLocaleString()} ${rows === 1 ? "entry" : "entries"} as ${FORMAT_LABEL[format]}`);
  if (res.headers.get("x-export-truncated") === "true") {
    toast.warning(`The file stops at ${Number(res.headers.get("x-export-max-rows") ?? rows).toLocaleString()} entries. Narrow the dates or filters to get the rest.`, { duration: 15_000 });
  }
}

function describe(filters: AuditFilters): string {
  const parts = [filters.actor && `actor ${filters.actor}`, filters.action && `area ${filters.action}`, filters.q && `search "${filters.q}"`].filter(Boolean);
  return parts.length ? `Using the filters on this page: ${parts.join(", ")}.` : "No filters are set on this page, so every entry is included.";
}

function ExportDialog({ format, filters, onClose }: { format: ExportFormat; filters: AuditFilters; onClose: () => void }) {
  const [outcome, setOutcome] = useState("");
  const [since, setSince] = useState("");
  const [until, setUntil] = useState("");
  const [busy, setBusy] = useState(false);
  const badRange = since !== "" && until !== "" && since > until;

  async function go() {
    const params = new URLSearchParams();
    if (filters.actor) params.set("actor", filters.actor);
    if (filters.action) params.set("action", filters.action);
    if (filters.q) params.set("q", filters.q);
    if (outcome) params.set("outcome", outcome);
    if (since) params.set("since", since);
    if (until) params.set("until", `${until}T23:59:59`); // a bare date would stop at the start of that day
    setBusy(true);
    try {
      await download(format, params);
      onClose();
    } catch (e) {
      toast.error(e, e instanceof ApiError && e.traceId ? { description: `Trace ID: ${e.traceId}` } : undefined);
      setBusy(false);
    }
  }

  return (
    <Dialog title={`Export audit log as ${FORMAT_LABEL[format]}`} onClose={onClose} width={460}
      description={describe(filters)}
      footer={<>
        <Button onClick={onClose}>Cancel</Button>
        <Button variant="primary" icon={<Download />} loading={busy} disabled={badRange} onClick={go}>Download</Button>
      </>}>
      <div className="flex flex-col gap-4">
        <Field label="Outcome"><Select value={outcome} onChange={setOutcome} options={OUTCOMES} aria-label="Outcome" className="w-full" /></Field>
        <div className="grid grid-cols-2 gap-3">
          <Field label="From date"><Input type="date" value={since} max={until || undefined} onChange={(e) => setSince(e.target.value)} aria-label="From date" /></Field>
          <Field label="To date" error={badRange ? "Must not be before the start date" : undefined}>
            <Input type="date" value={until} min={since || undefined} onChange={(e) => setUntil(e.target.value)} aria-label="To date" invalid={badRange} />
          </Field>
        </div>
        <p className="text-[12px] text-[var(--muted)]">
          Entries are written oldest first and carry their chain hashes, so the file can be checked against a verification. Large exports stop at a server limit and say so.
        </p>
      </div>
    </Dialog>
  );
}

/** Export menu for the audit page: pick CSV or NDJSON, then confirm the extra filters in a small dialog. */
export default function ExportControl({ filters }: { filters: AuditFilters }) {
  const [format, setFormat] = useState<ExportFormat | null>(null);
  return (
    <>
      <Menu align="end" trigger={<Button icon={<Download />}>Export</Button>} items={[
        { label: "CSV", description: "Opens in a spreadsheet", onSelect: () => setFormat("csv") },
        { label: "NDJSON", description: "One JSON object per line, for log tools", onSelect: () => setFormat("ndjson") },
      ]} />
      {format && <ExportDialog key={format} format={format} filters={filters} onClose={() => setFormat(null)} />}
    </>
  );
}
