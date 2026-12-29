// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { Lock, MessageSquare, Play, RotateCw, Trash2 } from "lucide-react";
import { api } from "@/app/lib";
import { Button, EmptyState, IconButton, Table, toast } from "@/components/shell";
import { ConfirmDialog, useFetch } from "@/components/ml/ui";
import LockedContent from "@/components/ai-governance/LockedContent";
import { fmtAgo } from "../../gateway/ui";
import { agentPath } from "./config";
import type { ConversationRow } from "./types";

/** Stored conversations of an agent that keeps memory. Opening one loads it into the Run panel so the next message continues it. */
export default function ConversationsTab({ name, activeId, onOpen }: { name: string; activeId: string | null; onOpen: (id: string) => Promise<void> }) {
  const { data, error, reload } = useFetch<{ items: ConversationRow[] }>(`${agentPath(name)}/conversations`);
  const [opening, setOpening] = useState<string | null>(null);
  const [deleting, setDeleting] = useState<ConversationRow | null>(null);

  async function open(id: string) {
    setOpening(id);
    try { await onOpen(id); } catch (e) { toast.error(e); } finally { setOpening(null); }
  }

  return (
    <div>
      <div className="mb-3 flex items-center gap-2">
        <span className="text-[var(--muted)]">Conversations are kept only while Memory is on for the agent.</span>
        <Button className="ml-auto" icon={<RotateCw />} onClick={reload}>Refresh</Button>
      </div>
      {data?.items.some((c) => c.content_locked) && <LockedContent className="mb-3" />}
      <Table
        rows={data?.items ?? []} rowKey={(c) => c.id} loading={!data && !error} error={error}
        columns={[
          { key: "title", header: "Conversation", cell: (c) => <span className="flex items-center gap-2">{c.content_locked ? <Lock size={14} aria-hidden className="shrink-0 text-[var(--muted)]" /> : <MessageSquare size={14} className="shrink-0 text-[var(--muted)]" />}<span className="truncate">{c.content_locked ? "Encrypted conversation" : c.title || c.id}</span>{c.id === activeId && <span className="shrink-0 text-[12px] text-[var(--muted)]">Open in the Run panel</span>}</span> },
          { key: "messages", header: "Messages", width: "12%", align: "right", cell: (c) => c.message_count },
          { key: "updated", header: "Last message", width: "18%", cell: (c) => fmtAgo(c.updated_at) },
          { key: "actions", header: "", width: "18%", align: "right", cell: (c) => (
            <span className="flex items-center justify-end gap-1">
              <Button size="sm" icon={<Play />} disabled={c.content_locked} loading={opening === c.id} onClick={() => { void open(c.id); }}>Continue</Button>
              <IconButton size="sm" label="Delete conversation" icon={<Trash2 />} onClick={() => setDeleting(c)} />
            </span>
          ) },
        ]}
        empty={<EmptyState compact title="No conversations" description="Turn on Memory in the configuration, save, and chat in the Run panel to keep conversations here." />}
      />
      {deleting && (
        <ConfirmDialog title="Delete conversation" confirmLabel="Delete" onCancel={() => setDeleting(null)}
          message={<>Delete <b>{deleting.title || deleting.id}</b> and its {deleting.message_count} message{deleting.message_count === 1 ? "" : "s"}? This cannot be undone.</>}
          onConfirm={async () => { await api(`/api/agents/conversations/${encodeURIComponent(deleting.id)}`, { method: "DELETE" }); setDeleting(null); toast.success("Conversation deleted"); reload(); }} />
      )}
    </div>
  );
}
