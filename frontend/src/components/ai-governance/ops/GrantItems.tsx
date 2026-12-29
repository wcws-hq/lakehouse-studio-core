// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { ArrowLeft, Eye } from "lucide-react";
import { useState } from "react";
import { ErrorBanner, useFetch } from "@/components/admin/ui";
import { Button, Dialog, EmptyState, Tabs, Table, type Column } from "@/components/shell";
import { PAGE_SIZE, type Grant, type GrantItem, type GrantItemRead } from "./types";
import { LoadMore, Notice, PanelSkeleton, fmtDateTime, timeLeft, useCursorList, useNow } from "./ui";

const CLOCK_MS = 1000;
const titleOf = (i: GrantItem) => (typeof i.title === "string" && i.title ? i.title : "(untitled)");

/** The grant's reason and the time left, always visible while someone reads another person's content. */
function GrantBanner({ grant }: { grant: Grant }) {
  const now = useNow(CLOCK_MS);
  const left = timeLeft(grant.expires_at, now);
  return (
    <Notice tone="warn" title={`Legal access to ${grant.owner_name}'s AI history: ${left}`}>
      Grant {grant.id}, opened {fmtDateTime(grant.created_at)} by {grant.admin_name}. Reason: &quot;{grant.reason}&quot;. Every list and every item you open is written to the audit log
      {grant.notify_owner ? " and the owner was told about this access" : ""}. Do not copy this content out of the system.
    </Notice>
  );
}

/** One item, read only. The content is kept in this component's memory for as long as the dialog is open and nowhere else. */
function Viewer({ grant, kind, id, onBack }: { grant: Grant; kind: string; id: string; onBack: () => void }) {
  const read = useFetch<GrantItemRead>(`/api/ai-protection/legal-access/${grant.id}/items/${encodeURIComponent(kind)}/${encodeURIComponent(id)}`);
  return (
    <div className="flex flex-col gap-3">
      <div><Button size="sm" variant="ghost" icon={<ArrowLeft />} onClick={onBack}>Back to the list</Button></div>
      {read.error && <ErrorBanner>{read.error}</ErrorBanner>}
      {!read.data && !read.error && <PanelSkeleton label="Opening the item" rows={4} />}
      {read.data && (
        <pre aria-label="Item content, read only" className="max-h-[420px] overflow-auto whitespace-pre-wrap break-words rounded-lg border border-[var(--line)] bg-[var(--surface-2)] p-3 text-[12px] leading-5 select-text">
          {typeof read.data.item === "string" ? read.data.item : JSON.stringify(read.data.item, null, 2)}
        </pre>
      )}
    </div>
  );
}

/** Items of one kind for a grant, paged with a cursor. Opening the list counts as a read and is audited. */
function ItemList({ grant, kind, onOpen }: { grant: Grant; kind: string; onOpen: (id: string) => void }) {
  const list = useCursorList<GrantItem>(`/api/ai-protection/legal-access/${grant.id}/items?kind=${encodeURIComponent(kind)}&limit=${PAGE_SIZE}`);
  const columns: Column<GrantItem>[] = [
    { key: "title", header: "Title", cell: (i) => <span className="truncate">{titleOf(i)}</span> },
    { key: "id", header: "Id", width: "220px", cell: (i) => <span className="mono truncate text-[12px] text-[var(--muted)]">{i.id}</span> },
    { key: "open", header: "", width: "90px", align: "right", cell: (i) => <Button size="sm" icon={<Eye />} onClick={() => onOpen(String(i.id))}>Open</Button> },
  ];
  return (
    <div>
      {list.error && <ErrorBanner>{list.error}</ErrorBanner>}
      <Table<GrantItem> columns={columns} rows={list.items} rowKey={(i) => String(i.id)} loading={list.loading} minWidth={560}
        empty={<EmptyState compact title={`No ${kind} items`} description="This person has nothing of this kind." />} />
      <LoadMore hasMore={list.hasMore} loading={list.loadingMore} onMore={() => void list.more()} />
    </div>
  );
}

/** Browser of an active grant: a tab per kind, the items of that kind and a read-only viewer. */
export default function GrantItems({ grant, onClose }: { grant: Grant; onClose: () => void }) {
  const [kind, setKind] = useState(grant.kinds[0] ?? "");
  const [item, setItem] = useState<string | null>(null);
  return (
    <Dialog title={`${grant.owner_name}'s AI history`} width={760} onClose={onClose} dismissOnBackdrop={false} footer={<Button onClick={onClose}>Close</Button>}>
      <div className="flex flex-col gap-3">
        <GrantBanner grant={grant} />
        {grant.kinds.length === 0 ? <EmptyState compact title="No kinds of content are registered" />
          : item ? <Viewer grant={grant} kind={kind} id={item} onBack={() => setItem(null)} /> : (
            <>
              <Tabs value={kind} onChange={setKind} tabs={grant.kinds.map((k) => ({ value: k, label: k }))} />
              <ItemList key={kind} grant={grant} kind={kind} onOpen={setItem} />
            </>
          )}
      </div>
    </Dialog>
  );
}
