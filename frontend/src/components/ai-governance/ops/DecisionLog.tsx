// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Lock } from "lucide-react";
import { useState } from "react";
import { ErrorBanner, useFetch } from "@/components/admin/ui";
import { Card } from "@/components/ops/dashboard/ui";
import { Badge, Button, Dialog, EmptyState, Field, Input, Select, Table, type Column } from "@/components/shell";
import { DECISIONS, PAGE_SIZE, type ActivitySummary, type Decision, type DecisionDetail, type DecisionRow } from "./types";
import { DECISION_LABEL, DecisionBadge, LoadMore, Notice, PanelSkeleton, fmtDateTime, fmtInt, fmtMillis, useCursorList } from "./ui";

const ANY = "";
type Filters = { decision: string; model: string; source: string; template: string; user: string };
const NO_FILTERS: Filters = { decision: ANY, model: ANY, source: ANY, template: ANY, user: ANY };

function listUrl(f: Filters, since: string): string {
  const q = new URLSearchParams({ limit: String(PAGE_SIZE), since });
  for (const [k, v] of Object.entries(f)) if (v.trim()) q.set(k, v.trim());
  return `/api/ai-governance/activity?${q}`;
}

function Meta({ label, children }: { label: string; children: React.ReactNode }) {
  return <div className="grid grid-cols-[130px_1fr] gap-2 py-1"><dt className="text-[var(--muted)]">{label}</dt><dd className="min-w-0 break-words">{children}</dd></div>;
}

/** One decision's metadata. Prompt text is never shown on this page: it is sealed and only its owner, or an active legal access grant, can open it. */
function DetailDialog({ id, onClose }: { id: string; onClose: () => void }) {
  const d = useFetch<DecisionDetail>(`/api/ai-governance/activity/${encodeURIComponent(id)}`);
  const row = d.data;
  return (
    <Dialog title="AI call details" width={600} onClose={onClose} footer={<Button onClick={onClose}>Close</Button>}>
      <div className="flex flex-col gap-3">
        <Notice title="Prompt text is not shown here" tone="info">
          This page shows metadata only. The prompt and the answer are sealed. Only the person who sent them can open them, or an administrator with an active legal access grant, which is audited and may notify the owner.
        </Notice>
        {d.error && <ErrorBanner>{d.error}</ErrorBanner>}
        {!row && !d.error && <PanelSkeleton label="Loading call details" rows={5} />}
        {row && (
          <dl className="text-[13px]">
            <Meta label="Decision"><DecisionBadge decision={row.decision} /></Meta>
            <Meta label="When">{fmtDateTime(row.ts)}</Meta>
            <Meta label="Person">{row.username ?? row.user_id ?? "n/a"}</Meta>
            <Meta label="Source">{row.source ?? "n/a"}{row.purpose ? `, ${row.purpose}` : ""}</Meta>
            <Meta label="Model">{row.model ?? "n/a"}{row.model_class ? ` (${row.model_class})` : ""}</Meta>
            <Meta label="Template">{row.template_name ?? "n/a"}{row.template_version ? ` v${row.template_version}` : ""}{row.template_id ? <span className="mono ml-2 text-[12px] text-[var(--muted)]">{row.template_id}</span> : null}</Meta>
            <Meta label="Scope">{Object.entries(row.scope).filter(([, v]) => v).map(([k, v]) => `${k}: ${v}`).join(", ") || "Workspace"}</Meta>
            <Meta label="Reasons">{row.reasons.length ? <ul className="list-disc pl-4">{row.reasons.map((r) => <li key={r}>{r}</li>)}</ul> : "None"}</Meta>
            <Meta label="Entities found">{Object.keys(row.entity_counts).length ? Object.entries(row.entity_counts).map(([k, n]) => `${k} x ${n}`).join(", ") : "None"}</Meta>
            <Meta label="Preflight">{fmtMillis(row.preflight_ms)}</Meta>
            <Meta label="Model latency">{fmtMillis(row.latency_ms)}</Meta>
            <Meta label="Tokens">{fmtInt(row.tokens_in)} in, {fmtInt(row.tokens_out)} out</Meta>
            <Meta label="Prompt fingerprint"><span className="mono text-[12px]">{row.prompt_hash ?? "n/a"}</span></Meta>
            <Meta label="Sealed content">
              <span className="inline-flex items-center gap-1.5"><Lock size={13} aria-hidden />{row.content_erased ? "Erased for good" : row.has_content ? "Stored sealed" : "Not stored (audit level)"}</span>
            </Meta>
          </dl>
        )}
      </div>
    </Dialog>
  );
}

const COLUMNS: Column<DecisionRow>[] = [
  { key: "ts", header: "When", width: "140px", cell: (r) => <span className="tnum">{fmtDateTime(r.ts)}</span> },
  { key: "decision", header: "Decision", width: "140px", cell: (r) => <DecisionBadge decision={r.decision} /> },
  { key: "user", header: "Person", width: "130px", cell: (r) => <span className="truncate">{r.username ?? "n/a"}</span> },
  { key: "model", header: "Model", cell: (r) => <span className="truncate">{r.model ?? "n/a"}</span> },
  { key: "template", header: "Template", cell: (r) => <span className="truncate">{r.template_name ?? "n/a"}</span> },
  { key: "source", header: "Source", width: "110px", cell: (r) => r.source ?? "n/a" },
  { key: "pre", header: "Preflight", width: "90px", align: "right", cell: (r) => <span className="tnum">{fmtMillis(r.preflight_ms)}</span> },
  { key: "tokens", header: "Tokens", width: "90px", align: "right", cell: (r) => <span className="tnum">{fmtInt((r.tokens_in ?? 0) + (r.tokens_out ?? 0))}</span> },
  { key: "reasons", header: "Reasons", cell: (r) => (r.reasons.length ? <Badge tone="neutral">{r.reasons[0]}{r.reasons.length > 1 ? ` +${r.reasons.length - 1}` : ""}</Badge> : null) },
];

/** The decisions table: filters, paging with a cursor and a details dialog. `since` bounds the list to the period chosen on the page. */
export default function DecisionLog({ summary }: { summary: ActivitySummary }) {
  const [draft, setDraft] = useState<Filters>(NO_FILTERS);
  const [applied, setApplied] = useState<Filters>(NO_FILTERS);
  const [open, setOpen] = useState<string | null>(null);
  const list = useCursorList<DecisionRow>(listUrl(applied, summary.since));
  const set = (k: keyof Filters) => (v: string) => setDraft((d) => ({ ...d, [k]: v }));
  const filtered = Object.values(applied).some((v) => v.trim());
  const options = (rows: { key: string }[]) => [{ value: ANY, label: "Any" }, ...rows.map((r) => ({ value: r.key, label: r.key || "(none)" }))];

  return (
    <Card title="Decisions" note="Newest first. Metadata only.">
      <form className="mb-3 flex flex-wrap items-end gap-3" onSubmit={(e) => { e.preventDefault(); setApplied(draft); }}>
        <Field label="Decision"><Select aria-label="Decision" className="w-[160px]" value={draft.decision} onChange={set("decision")}
          options={[{ value: ANY, label: "Any" }, ...DECISIONS.map((d: Decision) => ({ value: d, label: DECISION_LABEL[d] }))]} /></Field>
        <Field label="Model"><Select aria-label="Model" className="w-[180px]" value={draft.model} onChange={set("model")} options={options(summary.by_model)} /></Field>
        <Field label="Source"><Select aria-label="Source" className="w-[140px]" value={draft.source} onChange={set("source")} options={options(summary.by_source)} /></Field>
        <Field label="Template id"><Input aria-label="Template id" value={draft.template} onChange={(e) => set("template")(e.target.value)} wrapperClassName="w-[160px]" placeholder="Any" /></Field>
        <Field label="Person"><Input aria-label="Person" value={draft.user} onChange={(e) => set("user")(e.target.value)} wrapperClassName="w-[160px]" placeholder="Username" /></Field>
        <Button type="submit" variant="primary">Apply</Button>
        {filtered && <Button type="button" onClick={() => { setDraft(NO_FILTERS); setApplied(NO_FILTERS); }}>Clear</Button>}
      </form>
      {list.error && <ErrorBanner>{list.error}</ErrorBanner>}
      <Table<DecisionRow> columns={COLUMNS} rows={list.items} rowKey={(r) => r.id} loading={list.loading} minWidth={980} onRowClick={(r) => setOpen(r.id)}
        empty={<EmptyState compact title={filtered ? "No calls match these filters" : "No AI calls in this period"} description={filtered ? "Clear a filter or choose a longer period." : "Calls appear here as soon as someone uses Vyx, an agent or the gateway."} />} />
      <LoadMore hasMore={list.hasMore} loading={list.loadingMore} onMore={() => void list.more()} />
      {open && <DetailDialog id={open} onClose={() => setOpen(null)} />}
    </Card>
  );
}
