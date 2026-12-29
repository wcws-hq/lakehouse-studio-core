// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { MessageSquare, MoreVertical, X } from "lucide-react";
import { api } from "@/app/lib";
import { EmptyState, IconButton, Menu, Skeleton, cx, toast } from "@/components/shell";
import { ConfirmDialog } from "@/components/admin/ui";
import { downloadAiContent } from "@/components/export";
import type { VyxConversation } from "./types";
import { ago } from "./types";

/** Past chats of the signed-in user in this space: open, rename, delete. */
export default function HistoryPanel({ conversations, activeId, onSelect, onChanged, onDeleted, onClose }:
  { conversations: VyxConversation[] | null; activeId: string | null; onSelect: (id: string) => void; onChanged: () => void; onDeleted: (id: string) => void; onClose: () => void }) {
  const [renaming, setRenaming] = useState<{ id: string; title: string } | null>(null);
  const [deleting, setDeleting] = useState<VyxConversation | null>(null);

  async function commitRename() {
    if (!renaming) return;
    const { id, title } = renaming;
    setRenaming(null);
    if (!title.trim()) return;
    try { await api(`/api/vyx/conversations/${id}`, { method: "PATCH", body: JSON.stringify({ title: title.trim() }) }); toast.success("Conversation renamed"); onChanged(); } catch (e) { toast.error(e); }
  }

  return (
    <aside aria-label="Past chats" className="flex w-[340px] shrink-0 flex-col overflow-hidden rounded-xl border border-[var(--line)] bg-[var(--surface-1)] shadow-[var(--shadow-card)]">
      <div className="flex shrink-0 items-center border-b border-[var(--divider)] px-4 py-3">
        <h2 className="flex-1 text-[16px] font-semibold leading-6">Past chats</h2>
        <IconButton label="Close" icon={<X />} onClick={onClose} />
      </div>
      <div className="min-h-0 flex-1 overflow-auto p-2">
        {conversations === null && <div className="space-y-2 p-2"><Skeleton className="h-9" /><Skeleton className="h-9" /><Skeleton className="h-9" /></div>}
        {conversations?.length === 0 && <EmptyState compact art="list" title="No chats yet" description="Your conversations with this space show up here." />}
        {conversations?.map((c) => (
          <div key={c.id} className={cx("group flex min-h-[48px] items-center gap-1 rounded-lg pl-3 pr-1 transition-colors", c.id === activeId ? "bg-[var(--selected)] shadow-[inset_2px_0_0_var(--accent)]" : "hover:bg-[var(--hover)]")}>
            {renaming?.id === c.id ? (
              <input autoFocus value={renaming.title} maxLength={120} aria-label="Conversation name" onChange={(e) => setRenaming({ id: c.id, title: e.target.value })} onBlur={() => { void commitRename(); }}
                onKeyDown={(e) => { if (e.key === "Enter") void commitRename(); if (e.key === "Escape") setRenaming(null); }}
                className="my-1 h-8 min-w-0 flex-1 rounded border border-[var(--accent)] bg-[var(--surface-2)] px-2 outline-none shadow-[0_0_0_3px_var(--ring)]" />
            ) : (
              <button type="button" onClick={() => onSelect(c.id)} className="flex min-w-0 flex-1 cursor-pointer items-center gap-2.5 py-1.5 text-left">
                <MessageSquare size={14} className={cx("shrink-0", c.id === activeId ? "text-[var(--accent-text)]" : "text-[var(--muted)]")} />
                <span className="min-w-0 flex-1">
                  <span className="block truncate" title={c.title}>{c.title}</span>
                  <span className="block text-[12px] text-[var(--muted)]">{ago(c.updated_at)}</span>
                </span>
              </button>
            )}
            <Menu align="end" trigger={<IconButton size="sm" label={`Actions for ${c.title}`} icon={<MoreVertical />} className="opacity-0 focus-visible:opacity-100 group-hover:opacity-100" />}
              items={[{ label: "Rename", onSelect: () => setRenaming({ id: c.id, title: c.title }) },
                { label: "Export as Markdown", onSelect: () => { void downloadAiContent(`/api/vyx/conversations/${encodeURIComponent(c.id)}/export`, "conversation.md"); } },
                { type: "separator" }, { label: "Delete", danger: true, onSelect: () => setDeleting(c) }]} />
          </div>
        ))}
      </div>
      {deleting && (
        <ConfirmDialog danger title="Delete conversation" confirmLabel="Delete" onClose={() => setDeleting(null)} body={<>Delete <strong>{deleting.title}</strong>? This cannot be undone.</>}
          onConfirm={async () => { await api(`/api/vyx/conversations/${deleting.id}`, { method: "DELETE" }); toast.success("Conversation deleted"); onDeleted(deleting.id); }} />
      )}
    </aside>
  );
}
