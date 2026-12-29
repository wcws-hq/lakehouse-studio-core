// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { EllipsisVertical, ListChecks, Play, Plus } from "lucide-react";
import { api } from "@/app/lib";
import { Button, EmptyState, IconButton, Menu, Table, toast } from "@/components/shell";
import { useFetch } from "@/components/admin/ui";
import { ConfirmDialog, ErrorBox } from "@/components/ml/ui";
import { fmtAgo } from "@/components/ai/gateway/ui";
import CreateSetDialog from "./CreateSetDialog";
import NewRunDialog from "./NewRunDialog";
import type { AgentsStatus, EvalSetSummary } from "./types";
import { SectionHeader } from "./ui";

export default function SetsSection({ status }: { status: AgentsStatus | null }) {
  const router = useRouter();
  const { data, error, reload } = useFetch<{ items: EvalSetSummary[] }>("/api/evals/sets");
  const [creating, setCreating] = useState(false);
  const [deleting, setDeleting] = useState<EvalSetSummary | null>(null);
  const [runFor, setRunFor] = useState<string | null>(null);

  const href = (s: EvalSetSummary) => `/ai-gateway/evals/sets/${encodeURIComponent(s.id)}`;
  return (
    <section>
      <SectionHeader icon={<ListChecks />} hue="emerald" title="Eval sets" description="Questions with optional reference answers and grading rubrics to run against an agent or a model."
        actions={<Button icon={<Plus />} onClick={() => setCreating(true)}>Create eval set</Button>} />
      {error && <ErrorBox>{error}</ErrorBox>}
      <Table
        rows={data?.items ?? []} rowKey={(s) => s.id} onRowClick={(s) => router.push(href(s))} loading={!data && !error}
        columns={[
          { key: "name", header: "Name", width: "22%", cell: (s) => <Link href={href(s)} onClick={(e) => e.stopPropagation()} className="font-medium text-[var(--link)] hover:underline">{s.name}</Link> },
          { key: "desc", header: "Description", width: "34%", cell: (s) => (s.description ? <span title={s.description}>{s.description}</span> : <span className="text-[var(--muted)]">-</span>) },
          { key: "rows", header: "Rows", width: "8%", align: "right", cell: (s) => s.row_count.toLocaleString() },
          { key: "last", header: "Last run", width: "14%", cell: (s) => (s.last_run_at ? fmtAgo(s.last_run_at) : <span className="text-[var(--muted)]">Never</span>) },
          { key: "updated", header: "Updated", width: "14%", cell: (s) => fmtAgo(s.updated_at) },
          { key: "menu", header: <span className="sr-only">Actions</span>, width: "40px", cell: (s) => (
            <span onClick={(e) => e.stopPropagation()}>
              <Menu align="end" trigger={<IconButton label={`Actions for ${s.name}`} size="sm" icon={<EllipsisVertical />} />} items={[
                { label: "Edit rows", href: href(s) },
                { label: "Run this set", icon: <Play />, disabled: !status?.chat_ready || s.row_count === 0, onSelect: () => setRunFor(s.id) },
                { type: "separator" },
                { label: "Delete", danger: true, onSelect: () => setDeleting(s) },
              ]} />
            </span>
          ) },
        ]}
        empty={<EmptyState art="list" compact title="No eval sets yet" description="Create one by entering rows or importing a CSV or JSON file." />}
      />
      {creating && <CreateSetDialog onClose={() => setCreating(false)} onCreated={(s) => { setCreating(false); reload(); router.push(`/ai-gateway/evals/sets/${encodeURIComponent(s.id)}`); }} />}
      {runFor && status && <NewRunDialog status={status} presetSetId={runFor} onClose={() => setRunFor(null)} onCreated={(r) => router.push(`/ai-gateway/evals/runs/${encodeURIComponent(r.id)}`)} />}
      {deleting && (
        <ConfirmDialog title="Delete eval set" confirmLabel="Delete" onCancel={() => setDeleting(null)}
          message={<>Delete <strong>{deleting.name}</strong> and its {deleting.row_count} rows?</>}
          onConfirm={async () => { await api(`/api/evals/sets/${encodeURIComponent(deleting.id)}`, { method: "DELETE" }); setDeleting(null); toast.success("Eval set deleted"); reload(); }} />
      )}
    </section>
  );
}
