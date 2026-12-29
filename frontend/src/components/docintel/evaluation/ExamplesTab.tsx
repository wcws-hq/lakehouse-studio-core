// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useMemo, useState } from "react";
import { ChevronLeft, ChevronRight, Plus, Trash2 } from "lucide-react";
import { Badge, Button, EmptyState, IconButton, SearchInput, Table, toast, type Column } from "@/components/shell";
import { ConfirmDialog } from "@/components/ml/ui";
import { send } from "../api";
import { Card, Notice } from "../ui";
import type { EvalExample, EvalSetRecord } from "../types";
import { AddExamplesDialog } from "./AddExamplesDialog";
import { DocLink } from "./DocLink";

const PAGE = 25;

/** The Examples tab: the documents of a set with the labels and field values a correct run must produce. */
export function ExamplesTab({ set, examples, canManage, onChanged }: { set: EvalSetRecord; examples: EvalExample[]; canManage: boolean; onChanged: () => void }) {
  const [q, setQ] = useState("");
  const [offset, setOffset] = useState(0);
  const [adding, setAdding] = useState(false);
  const [removing, setRemoving] = useState<EvalExample | null>(null);
  const existing = useMemo(() => new Set(examples.map((e) => e.document_id)), [examples]);
  const needle = q.trim().toLowerCase();
  const filtered = useMemo(() => (needle
    ? examples.filter((e) => [e.document_id, e.notes, ...e.expected_labels, ...Object.keys(e.expected_fields)].some((s) => s.toLowerCase().includes(needle)))
    : examples), [examples, needle]);
  const page = filtered.slice(offset, offset + PAGE);

  const columns: Column<EvalExample>[] = [
    { key: "doc", header: "Document", width: "28%", cell: (e) => <DocLink projectId={set.project_id} documentId={e.document_id} /> },
    { key: "labels", header: "Expected labels", width: "26%", cell: (e) => (e.expected_labels.length
      ? <span className="flex min-w-0 gap-1 overflow-hidden" title={e.expected_labels.join(", ")}>{e.expected_labels.slice(0, 3).map((l) => <Badge key={l}>{l}</Badge>)}{e.expected_labels.length > 3 && <span className="text-[12px] text-[var(--muted)]">+{e.expected_labels.length - 3}</span>}</span>
      : <span className="text-[var(--faint)]">None</span>) },
    { key: "fields", header: "Expected fields", width: "140px", cell: (e) => {
      const names = Object.keys(e.expected_fields);
      return names.length ? <span title={names.join(", ")}>{names.length} field{names.length === 1 ? "" : "s"}</span> : <span className="text-[var(--faint)]">None</span>;
    } },
    { key: "notes", header: "Notes", cell: (e) => <span className="block truncate text-[var(--muted)]" title={e.notes}>{e.notes || "-"}</span> },
    { key: "actions", header: <span className="sr-only">Actions</span>, width: "56px", align: "right", cell: (e) => (
      <IconButton label={`Remove ${e.document_id} from the set`} icon={<Trash2 />} size="sm" disabled={!canManage} onClick={() => setRemoving(e)} />
    ) },
  ];

  return (
    <div className="flex flex-col gap-3">
      <div className="flex flex-wrap items-center gap-2">
        <SearchInput value={q} onValueChange={(v) => { setQ(v); setOffset(0); }} placeholder="Filter by document, label, field or note" aria-label="Filter examples" wrapperClassName="w-[320px]" />
        <div className="flex-1" />
        <Button variant="primary" icon={<Plus />} disabled={!canManage} title={canManage ? undefined : "Your role cannot change evaluation sets"} onClick={() => setAdding(true)}>Add examples</Button>
      </div>
      {set.auto && <Notice tone="info">Corrections made in review queues are added to this set automatically, with the corrected values as the expected answers.</Notice>}
      {examples.length === 0 ? (
        <EmptyState art="list" title="No examples yet"
          description="An example is a document with the answers you expect. Add some by hand, or correct documents in a review queue and let the corrections build the set."
          action={canManage ? <Button variant="primary" icon={<Plus />} onClick={() => setAdding(true)}>Add examples</Button> : undefined} />
      ) : (
        <Card flush>
          <Table columns={columns} rows={page} rowKey={(e) => e.document_id} minWidth={760}
            empty={<EmptyState compact art="search" title={`No examples match "${q}"`} />} />
          {filtered.length > PAGE && (
            <div className="flex items-center justify-end gap-2 border-t border-[var(--divider)] px-3 py-2 text-[12px] text-[var(--muted)]">
              <span>{offset + 1} to {Math.min(offset + PAGE, filtered.length)} of {filtered.length}</span>
              <IconButton label="Previous page" icon={<ChevronLeft />} size="sm" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - PAGE))} />
              <IconButton label="Next page" icon={<ChevronRight />} size="sm" disabled={offset + PAGE >= filtered.length} onClick={() => setOffset(offset + PAGE)} />
            </div>
          )}
        </Card>
      )}
      {adding && <AddExamplesDialog set={set} existing={existing} onClose={() => setAdding(false)} onAdded={() => { setAdding(false); onChanged(); }} />}
      {removing && (
        <ConfirmDialog title="Remove example" confirmLabel="Remove"
          message={<>Remove this document from <strong>{set.name}</strong>? The document itself stays in the project. Earlier runs keep their results.</>}
          onCancel={() => setRemoving(null)}
          onConfirm={async () => {
            await send("DELETE", `/api/docintel/eval/sets/${encodeURIComponent(set.id)}/examples/${encodeURIComponent(removing.document_id)}`);
            toast.success("Removed the example");
            setRemoving(null);
            onChanged();
          }} />
      )}
    </div>
  );
}
