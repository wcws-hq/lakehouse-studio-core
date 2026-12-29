// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { ChevronLeft, ChevronRight, ClipboardCheck, FileText } from "lucide-react";
import { Button, Dialog, EmptyState, IconButton, SearchInput, Skeleton, toast } from "@/components/shell";
import { api, send, useDebounced, useFetch } from "../api";
import { Notice, StatusChip } from "../ui";
import type { DocumentRow, EvalExample, EvalSetRecord, Page, RunRecord } from "../types";
import { ExpectedEditor, blankDraft, draftFromValues, draftIssue, draftToExample, type ExpectedDraft } from "./ExpectedEditor";
import { useSchemaFields, useTaxonomyLabels } from "./shared";

const PAGE = 20;

/** Step one: choose documents of the project. Documents already in the set are shown but cannot be chosen again. */
function PickDocuments({ projectId, existing, selected, onToggle }: { projectId: string; existing: Set<string>; selected: Map<string, DocumentRow>; onToggle: (d: DocumentRow) => void }) {
  const [q, setQ] = useState("");
  const dq = useDebounced(q);
  const [offset, setOffset] = useState(0);
  const query = `limit=${PAGE}&offset=${offset}${dq ? `&q=${encodeURIComponent(dq)}` : ""}`;
  const docs = useFetch<Page<DocumentRow>>(`/api/docintel/projects/${encodeURIComponent(projectId)}/documents?${query}`);
  const rows = docs.data?.items ?? [];
  const total = docs.data?.total ?? 0;
  return (
    <div className="flex flex-col gap-3">
      <SearchInput value={q} onValueChange={(v) => { setQ(v); setOffset(0); }} placeholder="Search documents by name" aria-label="Search documents" wrapperClassName="w-full" />
      {docs.error ? <Notice tone="err">{docs.error} <button type="button" className="underline" onClick={docs.reload}>Retry</button></Notice>
        : !docs.data ? <div role="status" aria-label="Loading documents" className="flex flex-col gap-2">{Array.from({ length: 5 }, (_, i) => <Skeleton key={i} className="h-9" />)}</div>
        : rows.length === 0 ? <EmptyState compact art="search" title={dq ? `No documents match "${dq}"` : "This project has no documents yet"} description={dq ? undefined : "Upload documents on the Documents tab first."} />
        : (
          <ul className="divide-y divide-[var(--divider)] rounded-lg border border-[var(--line)]">
            {rows.map((d) => {
              const taken = existing.has(d.id);
              return (
                <li key={d.id}>
                  <label className={`flex items-center gap-3 px-3 py-2 ${taken ? "cursor-not-allowed opacity-55" : "cursor-pointer hover:bg-[var(--hover)]"}`}>
                    <input type="checkbox" className="size-4 shrink-0 accent-[var(--accent)]" disabled={taken} checked={selected.has(d.id)} onChange={() => onToggle(d)} />
                    <FileText size={16} aria-hidden className="shrink-0 text-[var(--muted)]" />
                    <span className="min-w-0 flex-1">
                      <span className="block truncate font-medium" title={d.filename}>{d.filename}</span>
                      <span className="block text-[12px] text-[var(--muted)]">{taken ? "Already in this set" : `${d.pages ?? "?"} page${d.pages === 1 ? "" : "s"}${d.latest?.label ? `, latest label ${d.latest.label}` : ""}`}</span>
                    </span>
                    <StatusChip status={d.status} />
                  </label>
                </li>
              );
            })}
          </ul>
        )}
      {total > PAGE && (
        <div className="flex items-center justify-end gap-2 text-[12px] text-[var(--muted)]">
          <span>{offset + 1} to {Math.min(offset + PAGE, total)} of {total}</span>
          <IconButton label="Previous page" icon={<ChevronLeft />} size="sm" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - PAGE))} />
          <IconButton label="Next page" icon={<ChevronRight />} size="sm" disabled={offset + PAGE >= total} onClick={() => setOffset(offset + PAGE)} />
        </div>
      )}
    </div>
  );
}

/**
 * Adds examples to a set in two steps: choose documents, then write the expected labels and field values of each (a form generated from the set's schema,
 * or JSON). "Fill from the latest result" starts from what the pipeline produced last, so a person only corrects it.
 */
export function AddExamplesDialog({ set, existing, onClose, onAdded }: { set: EvalSetRecord; existing: Set<string>; onClose: () => void; onAdded: () => void }) {
  const schema = useSchemaFields(set.schema_ref);
  const labelChoices = useTaxonomyLabels(set.taxonomy_ref);
  const [step, setStep] = useState<"pick" | "answers">("pick");
  const [selected, setSelected] = useState<Map<string, DocumentRow>>(new Map());
  const [drafts, setDrafts] = useState<Record<string, ExpectedDraft>>({});
  const [index, setIndex] = useState(0);
  const [filling, setFilling] = useState(false);
  const [busy, setBusy] = useState(false);

  const docs = [...selected.values()];
  const fields = set.schema_ref ? schema.fields : null;
  const schemaLoading = !!set.schema_ref && schema.fields === null && !schema.error;
  const draftOf = (id: string): ExpectedDraft => drafts[id] ?? blankDraft(!!fields);
  const issues = docs.map((d) => draftIssue(draftOf(d.id), fields));
  const current = docs[Math.min(index, docs.length - 1)];

  const toggle = (d: DocumentRow) => setSelected((cur) => {
    const next = new Map(cur);
    if (next.has(d.id)) next.delete(d.id); else next.set(d.id, d);
    return next;
  });

  async function fill(d: DocumentRow) {
    if (!d.latest) return;
    setFilling(true);
    try {
      const run = await api<RunRecord>(`/api/docintel/runs/${encodeURIComponent(d.latest.run_id)}`);
      const base = draftOf(d.id);
      const values = run.extraction?.values ?? {};
      const labels = (run.classification?.labels ?? []).map((l) => (l.path.length ? l.path.join("/") : l.label));
      setDrafts((cur) => ({ ...cur, [d.id]: { ...base, ...draftFromValues(values, fields), labels, mode: fields ? base.mode : "json" } }));
      toast.success(`Filled from the latest result of ${d.filename}`, { description: "Check every value, then correct what is wrong." });
    } catch (e) { toast.error(e); } finally { setFilling(false); }
  }

  async function submit() {
    setBusy(true);
    try {
      const body: EvalExample[] = docs.map((d) => draftToExample(d.id, draftOf(d.id), fields));
      await send("POST", `/api/docintel/eval/sets/${encodeURIComponent(set.id)}/examples`, body);
      toast.success(`Added ${body.length} example${body.length === 1 ? "" : "s"} to ${set.name}`);
      onAdded();
    } catch { setBusy(false); }
  }

  const footer = step === "pick" ? (
    <>
      <span className="mr-auto self-center text-[var(--muted)]">{selected.size} selected</span>
      <Button onClick={onClose}>Cancel</Button>
      <Button variant="primary" disabled={selected.size === 0} iconRight={<ChevronRight />} onClick={() => { setIndex(0); setStep("answers"); }}>Expected answers</Button>
    </>
  ) : (
    <>
      <Button icon={<ChevronLeft />} onClick={() => setStep("pick")} disabled={busy}>Documents</Button>
      <Button onClick={onClose} disabled={busy}>Cancel</Button>
      <Button variant="primary" loading={busy} disabled={issues.some(Boolean) || schemaLoading} onClick={submit}>Add {docs.length} example{docs.length === 1 ? "" : "s"}</Button>
    </>
  );

  return (
    <Dialog title="Add examples" width={760} onClose={() => { if (!busy) onClose(); }}
      description={step === "pick" ? "Choose the documents whose correct answers you know." : "Write what a correct run must produce for each document."} footer={footer}>
      {step === "pick" ? (
        <div className="flex flex-col gap-3">
          <PickDocuments projectId={set.project_id} existing={existing} selected={selected} onToggle={toggle} />
          {set.auto && <Notice tone="info">This set is also fed by review: documents a person corrects in a review queue are added with their corrected values.</Notice>}
        </div>
      ) : current && (
        <div className="flex flex-col gap-4">
          <div className="flex flex-wrap items-center gap-2">
            <IconButton label="Previous document" icon={<ChevronLeft />} size="sm" disabled={index === 0} onClick={() => setIndex(index - 1)} />
            <div className="min-w-0 flex-1">
              <div className="truncate font-medium" title={current.filename}>{current.filename}</div>
              <div className="text-[12px] text-[var(--muted)]">Document {Math.min(index, docs.length - 1) + 1} of {docs.length}{issues[docs.indexOf(current)] ? `: ${issues[docs.indexOf(current)]}` : ""}</div>
            </div>
            <IconButton label="Next document" icon={<ChevronRight />} size="sm" disabled={index >= docs.length - 1} onClick={() => setIndex(index + 1)} />
            <Button size="sm" icon={<ClipboardCheck />} loading={filling} disabled={!current.latest} title={current.latest ? undefined : "This document has no result yet"} onClick={() => void fill(current)}>Fill from the latest result</Button>
          </div>
          {schema.error && <Notice tone="err">The schema of this set could not be read ({schema.error}). Expected fields are entered as JSON.</Notice>}
          {schemaLoading ? <Skeleton className="h-40" /> : (
            <ExpectedEditor key={current.id} draft={draftOf(current.id)} fields={fields} labelChoices={labelChoices}
              onChange={(next) => setDrafts((cur) => ({ ...cur, [current.id]: next }))} />
          )}
        </div>
      )}
    </Dialog>
  );
}
