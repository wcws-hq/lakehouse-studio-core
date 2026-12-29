// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useMemo, useState } from "react";
import { ArrowLeft, Trash2 } from "lucide-react";
import { Button, Dialog, IconButton, SearchInput, Spinner, cx, toast } from "@/components/shell";
import { clearChats, deleteChat, forgetAllChats, listChats } from "./api";
import { groupChats, relativeTime } from "./logic";
import type { ChatSummary } from "./types";

type Props = {
  activeId: string | null;
  onOpen(id: string): Promise<void>;
  onDeleted(id: string): void;
  onClearedAll(): void;
  onBack(): void;
};

/** Past chats from the server, grouped by day, with search, delete one and clear all. */
export default function HistoryView({ activeId, onOpen, onDeleted, onClearedAll, onBack }: Props) {
  const [query, setQuery] = useState("");
  const [items, setItems] = useState<ChatSummary[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [opening, setOpening] = useState<string | null>(null);
  const [confirmClear, setConfirmClear] = useState(false);
  const [clearing, setClearing] = useState(false);

  useEffect(() => {
    let alive = true;
    const t = window.setTimeout(() => {
      listChats(query).then((r) => { if (alive) { setItems(r); setError(null); } }).catch((e: Error) => { if (alive) setError(e.message); });
    }, query ? 250 : 0);
    return () => { alive = false; clearTimeout(t); };
  }, [query]);

  const groups = useMemo(() => groupChats(items ?? []), [items]);

  async function open(id: string) {
    setOpening(id);
    try { await onOpen(id); } catch (e) { toast.error(e); setOpening(null); }
  }

  async function remove(id: string) {
    try {
      await deleteChat(id);
      toast.success("Chat deleted");
      setItems((l) => l?.filter((c) => c.id !== id) ?? null);
      onDeleted(id);
    } catch (e) { toast.error(e); }
  }

  async function clearAll() {
    setClearing(true);
    try {
      await clearChats();
      toast.success("Deleted all chats");
      forgetAllChats();
      setItems([]);
      onClearedAll();
      setConfirmClear(false);
    } catch (e) { toast.error(e); } finally { setClearing(false); }
  }

  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="flex shrink-0 items-center gap-1 px-2 pb-2">
        <IconButton label="Back to chat" icon={<ArrowLeft />} size="sm" onClick={onBack} />
        <h3 className="flex-1 font-semibold">Chat history</h3>
        <Button size="sm" variant="ghost" disabled={!items?.length} onClick={() => setConfirmClear(true)}>Clear all</Button>
      </div>
      <div className="shrink-0 px-3 pb-2"><SearchInput value={query} onValueChange={setQuery} placeholder="Search chats" aria-label="Search chats" wrapperClassName="w-full" /></div>
      <div className="min-h-0 flex-1 overflow-auto px-2 pb-2">
        {error && <div role="alert" className="px-2 py-2 text-[var(--err)]">{error}</div>}
        {items === null && !error && <div className="flex items-center gap-2 px-2 py-2 text-[var(--muted)]"><Spinner size={14} />Loading...</div>}
        {items?.length === 0 && <div className="px-2 py-4 text-[var(--muted)]">{query ? "No chats match your search." : "No chats yet. Your conversations with Vyx will show up here."}</div>}
        {groups.map((g) => (
          <section key={g.label} aria-label={g.label}>
            <h4 className="px-2 pb-1 pt-3 text-[12px] font-semibold text-[var(--muted)]">{g.label}</h4>
            {g.items.map((c) => (
              <div key={c.id} className={cx("group flex items-center rounded pr-1", c.id === activeId ? "bg-[var(--selected)]" : "hover:bg-[var(--hover)]")}>
                <button type="button" disabled={opening !== null} onClick={() => { void open(c.id); }} className="min-w-0 flex-1 px-2 py-1.5 text-left">
                  <span className="block truncate" title={c.title}>{c.title || "Untitled chat"}</span>
                  <span className="block truncate text-[12px] text-[var(--muted)]">
                    {relativeTime(c.updated_at)}{c.context?.tab_name ? `, ${c.context.tab_name}` : ""}
                  </span>
                </button>
                {opening === c.id
                  ? <Spinner size={14} className="mr-1" />
                  : <IconButton size="sm" label={`Delete ${c.title || "chat"}`} icon={<Trash2 />} onClick={() => { void remove(c.id); }} className="opacity-0 focus-visible:opacity-100 group-hover:opacity-100" />}
              </div>
            ))}
          </section>
        ))}
      </div>
      {confirmClear && (
        <Dialog title="Clear all chats" onClose={() => setConfirmClear(false)} width={420}
          footer={<><Button onClick={() => setConfirmClear(false)}>Cancel</Button><Button variant="danger" loading={clearing} onClick={() => { void clearAll(); }}>Clear all</Button></>}>
          Delete every saved chat with Vyx from this workspace? This cannot be undone.
        </Dialog>
      )}
    </div>
  );
}
