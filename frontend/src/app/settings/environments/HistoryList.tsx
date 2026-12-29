// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { Undo2 } from "lucide-react";
import { api } from "@/app/lib";
import { ArrowRight } from "lucide-react";
import { ConfirmDialog, ErrorBanner, fmtTime, useFetch } from "@/components/admin/ui";
import { Badge, Button, EmptyState, Table, toast, type Column } from "@/components/shell";
import { useEnvironment } from "@/components/env/envStore";
import { TypedConfirmDialog } from "@/components/env/TypedConfirmDialog";
import type { HistoryEntry } from "@/components/env/types";
import { countsText, RunBadge } from "./promotionUi";

/** Past promotions, newest first, with rollback for the ones that can be undone. */
export function HistoryList() {
  const { items } = useEnvironment();
  const { data, error, reload } = useFetch<{ items: HistoryEntry[] }>("/api/environments/promotions?limit=100");
  const [rolling, setRolling] = useState<HistoryEntry | null>(null);
  const name = (slug: string) => items.find((e) => e.slug === slug)?.name ?? slug;

  if (error) return <ErrorBanner>{error}</ErrorBanner>;

  async function rollback(entry: HistoryEntry, confirm: string | null) {
    await api(`/api/environments/promotions/${entry.id}/rollback`, { method: "POST", body: JSON.stringify({ confirm }) });
    toast.success(`Promotion to ${name(entry.target)} rolled back`);
    reload();
  }

  const target = rolling ? items.find((e) => e.slug === rolling.target) : undefined;
  const typed = !!target?.protected && target.require_confirm;

  const columns: Column<HistoryEntry>[] = [
    { key: "ts", header: "Time", width: "190px", cell: (h) => <span className="text-[var(--muted)]">{fmtTime(h.ts)}</span> },
    { key: "actor", header: "Actor", width: "16%", cell: (h) => h.actor },
    { key: "route", header: "Source to target", width: "20%", cell: (h) => <span className="inline-flex items-center gap-1.5"><span className="font-medium">{name(h.source)}</span><ArrowRight size={12} className="text-[var(--muted)]" aria-hidden /><span className="font-medium">{name(h.target)}</span></span> },
    { key: "status", header: "Status", width: "170px", cell: (h) => <span className="inline-flex items-center gap-1.5"><RunBadge status={h.status} />{h.rolled_back_at && <Badge>Rolled back</Badge>}</span> },
    { key: "items", header: "Items and note", cell: (h) => <span title={h.note || undefined}>{countsText(h.counts)}{h.note && <span className="ml-2 text-[var(--muted)]">{h.note}</span>}</span> },
    { key: "actions", header: <span className="sr-only">Actions</span>, width: "140px", align: "right", cell: (h) => (h.rollback_available && !h.rolled_back_at ? <Button size="sm" icon={<Undo2 />} onClick={() => setRolling(h)}>Roll back</Button> : null) },
  ];

  return (
    <div>
      <Table columns={columns} rows={data?.items ?? []} rowKey={(h) => h.id} loading={!data}
        empty={<EmptyState art="list" title="No promotions yet" description="Promotions you run appear here, newest first, with a way to roll back the ones that can be undone." />} />
      {rolling && !typed && (
        <ConfirmDialog title="Roll back promotion" confirmLabel="Roll back" onClose={() => setRolling(null)}
          body={<>Restore {name(rolling.target)} to how it was before this promotion from {name(rolling.source)} ({countsText(rolling.counts)}). Assets created by the promotion are deleted.</>}
          onConfirm={() => rollback(rolling, null)} />
      )}
      {rolling && typed && target && (
        <TypedConfirmDialog title="Roll back promotion" expected={target.name} label="environment name" confirmLabel="Roll back" danger
          body={<>Restore the protected environment <strong>{target.name}</strong> to how it was before this promotion ({countsText(rolling.counts)}). Assets created by the promotion are deleted.</>}
          onConfirm={(c) => rollback(rolling, c)} onClose={() => setRolling(null)} />
      )}
    </div>
  );
}
