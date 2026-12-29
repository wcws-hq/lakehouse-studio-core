// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useId, useMemo, useState } from "react";
import Link from "next/link";
import { ChevronLeft, ChevronRight, FileUp, Plus } from "lucide-react";
import { Badge, Button, Chip, Dialog, EmptyState, Field, SearchInput, Select, Skeleton, Table, TextArea, toast, type Column } from "@/components/shell";
import type { ConfigCtx } from "../ConfigEditorFrame";
import { send, useDebounced, useDocAccess, useFetch } from "../api";
import { projectHref, useProjectCtx } from "../ProjectShell";
import type { ConfigVersion, Page, Taxonomy } from "../types";
import { ExampleCsvImportDialog } from "./ExampleCsvImport";
import { Card, LoadError, Notice, fmtNum, leafLabel, whenShort } from "../ui";
import type { TrainingExample } from "./model";
import { leafPaths } from "./tree";

const PAGE_SIZE = 25;

/** The labels of the last saved version of the taxonomy: the server checks every stored example against them. */
type SavedLabels = { version: string | null; leaves: string[]; multi: boolean; loading: boolean; error: string | null };

/** Dialog that stores one reviewed text with its label(s) as a training example. Labels come from the saved version of the taxonomy, which the server checks against. */
function AddExampleDialog({ ctx, saved, onClose, onAdded }: { ctx: ConfigCtx<Taxonomy>; saved: SavedLabels; onClose: () => void; onAdded: () => void }) {
  const { version, leaves, multi } = saved;
  const [text, setText] = useState("");
  const [chosen, setChosen] = useState<string[]>([]);
  const [filter, setFilter] = useState("");
  const [busy, setBusy] = useState(false);
  const group = useId();
  const shown = leaves.filter((l) => l.toLowerCase().includes(filter.trim().toLowerCase()));

  async function add() {
    setBusy(true);
    try {
      const r = await send<{ added: number; replaced: number; total: number }>("POST", `/api/docintel/taxonomies/${encodeURIComponent(ctx.record.id)}/training-examples`, { items: [{ text: text.trim(), labels: chosen }] });
      toast.success(r.added > 0 ? "Example added" : "Example updated", { description: r.added > 0 ? `${fmtNum(r.total)} reviewed examples in total.` : "This text was already stored, so it now carries the labels you chose." });
      onAdded();
      onClose();
    } catch { setBusy(false); }
  }

  return (
    <Dialog title="Add a training example" width={560} onClose={() => { if (!busy) onClose(); }}
      description="A text you already know the label of. It teaches the trained model the same way a reviewer's correction does."
      footer={<><Button onClick={onClose} disabled={busy}>Cancel</Button><Button variant="primary" icon={<Plus />} loading={busy} disabled={!text.trim() || chosen.length === 0} onClick={() => void add()}>Add example</Button></>}>
      <div className="flex flex-col gap-4">
        {ctx.dirty && <Notice tone="info">Only labels of the last saved version ({version}) can be used. Save your changes first to use new labels.</Notice>}
        <Field label="Text" required hint="The document text, or a typical excerpt of it.">
          <TextArea value={text} onChange={(e) => setText(e.target.value)} rows={6} maxLength={20000} />
        </Field>
        <fieldset className="flex flex-col gap-1.5">
          <legend className="mb-1 font-medium">{multi ? "Labels" : "Label"}<span className="ml-0.5 text-[var(--err)]">*</span></legend>
          {saved.error ? <Notice tone="err">{saved.error}</Notice>
            : saved.loading ? <Skeleton className="h-24 rounded-lg" />
              : leaves.length === 0 ? <p className="text-[var(--muted)]">The saved version has no labels.</p>
                : (
                  <>
                    <SearchInput value={filter} onValueChange={setFilter} placeholder="Filter labels" aria-label="Filter labels" wrapperClassName="w-full" />
                    <div className="max-h-[200px] overflow-auto rounded-lg border border-[var(--line)] p-1">
                      {shown.map((l) => {
                        const on = chosen.includes(l);
                        return (
                          <label key={l} className="flex min-h-8 cursor-pointer items-center gap-2 rounded-md px-2 hover:bg-[var(--hover)]">
                            <input type={multi ? "checkbox" : "radio"} name={group} checked={on} className="size-4 accent-[var(--accent)]"
                              onChange={() => setChosen(multi ? (on ? chosen.filter((c) => c !== l) : [...chosen, l]) : [l])} />
                            <span className="min-w-0 flex-1 truncate font-mono text-[12px]" title={l}>{l}</span>
                          </label>
                        );
                      })}
                      {shown.length === 0 && <p className="px-2 py-3 text-[var(--muted)]">No label matches.</p>}
                    </div>
                  </>
                )}
        </fieldset>
      </div>
    </Dialog>
  );
}

/** The reviewed labeled texts a taxonomy trains on: search, filter by label, page through them, add one by hand. */
export function TrainingExamples({ ctx, labelCounts, onChanged }: { ctx: ConfigCtx<Taxonomy>; labelCounts: Record<string, number>; onChanged: () => void }) {
  const { project } = useProjectCtx();
  const access = useDocAccess();
  const id = ctx.record.id;
  const [q, setQ] = useState("");
  const [label, setLabel] = useState("");
  const [offset, setOffset] = useState(0);
  const [adding, setAdding] = useState(false);
  const [importing, setImporting] = useState(false);
  const version = ctx.record.latest?.version ?? null;
  const stored = useFetch<ConfigVersion>(version ? `/api/docintel/taxonomies/${encodeURIComponent(id)}/versions/${encodeURIComponent(version)}` : null);
  const savedBody = stored.data?.body as Taxonomy | null | undefined;
  const saved = useMemo<SavedLabels>(() => ({ version, leaves: savedBody ? leafPaths(savedBody.labels) : [], multi: savedBody?.multi_label ?? false, loading: !savedBody && !stored.error, error: stored.error }), [version, savedBody, stored.error]);
  const dq = useDebounced(q);
  const params = new URLSearchParams({ limit: String(PAGE_SIZE), offset: String(offset) });
  if (dq.trim()) params.set("q", dq.trim());
  if (label) params.set("label", label);
  const list = useFetch<Page<TrainingExample>>(`/api/docintel/taxonomies/${encodeURIComponent(id)}/training-examples?${params}`);
  const labels = useMemo(() => [...new Set([...leafPaths(ctx.body.labels), ...Object.keys(labelCounts)])].sort((a, b) => (labelCounts[a] ?? 0) - (labelCounts[b] ?? 0) || a.localeCompare(b)), [ctx.body.labels, labelCounts]);
  const total = list.data?.total ?? 0;
  const filtered = dq.trim() !== "" || label !== "";

  const columns: Column<TrainingExample>[] = [
    { key: "text", header: "Text", cell: (e) => <span title={e.text}>{e.text}</span> },
    { key: "labels", header: "Labels", width: "26%", cell: (e) => <span className="flex flex-wrap gap-1">{e.labels.map((l) => <span key={l} title={l}><Badge tone="info">{leafLabel(l)}</Badge></span>)}</span> },
    { key: "source", header: "Source", width: "96px", cell: (e) => <Badge>{e.source || "review"}</Badge> },
    { key: "by", header: "Added by", width: "110px", cell: (e) => <span title={e.created_by}>{e.created_by || "-"}</span> },
    { key: "at", header: "Added", width: "140px", cell: (e) => whenShort(e.created_at) },
    { key: "doc", header: "Document", width: "96px", cell: (e) => (e.document_id ? <Link className="text-[var(--accent-text)] hover:underline" href={projectHref(project.id, "documents", e.document_id)}>Open</Link> : <span className="text-[var(--faint)]">Manual</span>) },
  ];

  return (
    <div className="flex flex-col gap-4">
      <Card title="Examples per label" hint="Select a label to see only its examples. A label needs at least two reviewed examples before the trained model can learn it.">
        {labels.length === 0 ? <p className="text-[var(--muted)]">The taxonomy has no labels yet.</p> : (
          <div className="flex max-h-[132px] flex-wrap gap-1.5 overflow-auto" role="group" aria-label="Filter by label">
            {labels.map((l) => (
              <Chip key={l} selected={label === l} onClick={() => { setLabel(label === l ? "" : l); setOffset(0); }}>
                <span className="max-w-[200px] truncate" title={l}>{l}</span>
                <span className={(labelCounts[l] ?? 0) < 2 ? "text-[var(--warn)]" : "text-[var(--muted)]"}>{labelCounts[l] ?? 0}</span>
              </Chip>
            ))}
          </div>
        )}
      </Card>
      <div className="flex flex-wrap items-center gap-2">
        <SearchInput value={q} onValueChange={(v) => { setQ(v); setOffset(0); }} placeholder="Search the text of examples" aria-label="Search examples" />
        <Select value={label} onChange={(v) => { setLabel(v); setOffset(0); }} aria-label="Label" className="w-[220px]"
          options={[{ value: "", label: "All labels" }, ...labels.map((l) => ({ value: l, label: l, description: `${labelCounts[l] ?? 0} examples` }))]} />
        <div className="flex-1" />
        <Button icon={<FileUp />} disabled={!access?.manage} title={access && !access.manage ? "Your role cannot add examples" : undefined} onClick={() => setImporting(true)}>Import CSV</Button>
        <Button variant="primary" icon={<Plus />} disabled={!access?.manage} title={access && !access.manage ? "Your role cannot add examples" : undefined} onClick={() => setAdding(true)}>Add example</Button>
      </div>
      {list.error ? <LoadError title="The training examples could not be loaded" message={list.error} onRetry={list.reload} />
        : list.data && total === 0 && !filtered ? (
          <EmptyState art="list" title="No reviewed examples yet"
            description={<>Examples appear here when a reviewer accepts or corrects a label in <Link className="text-[var(--accent-text)] underline" href={projectHref(project.id, "review")}>Review</Link>. You can also add a text and its label by hand.</>}
            action={access?.manage ? <Button variant="primary" icon={<Plus />} onClick={() => setAdding(true)}>Add example</Button> : undefined} />
        ) : (
          <Card flush>
            <Table columns={columns} rows={list.data?.items ?? []} rowKey={(e) => e.id} loading={!list.data} minWidth={820}
              empty={<EmptyState compact art="search" title="No examples match" description="Change or clear the search and the label filter." />} />
            {list.data && total > 0 && (
              <div className="flex items-center justify-end gap-2 border-t border-[var(--divider)] px-3 py-2 text-[13px]">
                <span className="mr-1 tabular-nums text-[var(--muted)]">{offset + 1} to {Math.min(total, offset + PAGE_SIZE)} of {fmtNum(total)}</span>
                <Button size="sm" icon={<ChevronLeft />} disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - PAGE_SIZE))}>Previous</Button>
                <Button size="sm" iconRight={<ChevronRight />} disabled={offset + PAGE_SIZE >= total} onClick={() => setOffset(offset + PAGE_SIZE)}>Next</Button>
              </div>
            )}
          </Card>
        )}
      {adding && <AddExampleDialog ctx={ctx} saved={saved} onClose={() => setAdding(false)} onAdded={() => { list.reload(); onChanged(); }} />}
      {importing && <ExampleCsvImportDialog ctx={ctx} leaves={saved.leaves} multi={saved.multi} version={saved.version} onClose={() => setImporting(false)} onImported={() => { list.reload(); onChanged(); }} />}
    </div>
  );
}
