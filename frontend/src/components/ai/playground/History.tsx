// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useRef, useState } from "react";
import { Download, History as HistoryIcon, Plus, Trash2 } from "lucide-react";
import { api } from "@/app/lib";
import { Button, Dialog, IconButton, Popover, cx, toast } from "@/components/shell";
import { fmtAgo } from "@/components/ml/ui";
import { downloadAiContent } from "@/components/export";
import type { Playground } from "./usePlayground";
import type { SavedConversation } from "./types";

/** Saved chats: reopen one, start a new one, or delete. Every chat is saved when its first message is sent. */
export default function History({ pg }: { pg: Playground }) {
  const [open, setOpen] = useState(false);
  const [items, setItems] = useState<SavedConversation[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [deleting, setDeleting] = useState<SavedConversation | null>(null);
  const btn = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    if (!open) return;
    api<{ items: SavedConversation[] }>("/api/playground/conversations").then((r) => { setItems(r.items); setError(null); }).catch((e: Error) => setError(e.message));
  }, [open, pg.version]);

  return (
    <>
      <Button ref={btn} icon={<HistoryIcon />} onClick={() => setOpen((o) => !o)} aria-expanded={open}>History</Button>
      <Popover anchorRef={btn} open={open} onClose={() => setOpen(false)} ignore={[btn]} align="end" label="Saved chats" role="dialog" className="w-[360px] max-w-[calc(100vw-16px)]">
        <div className="flex flex-col gap-1 p-2">
          <Button icon={<Plus />} onClick={() => { pg.newChat(); setOpen(false); }}>New chat</Button>
          <div className="mt-1 max-h-[360px] overflow-auto">
            {error && <div className="px-2 py-2 text-[var(--err)]">{error}</div>}
            {!error && items === null && <div className="px-2 py-2 text-[var(--muted)]">Loading...</div>}
            {items?.length === 0 && <div className="px-2 py-2 text-[var(--muted)]">Chats you send are saved here.</div>}
            {items?.map((c) => (
              <div key={c.id} className={cx("group flex items-center rounded", c.id === pg.convId ? "bg-[var(--selected)]" : "hover:bg-[var(--hover)]")}>
                <button type="button" className="min-w-0 flex-1 px-2 py-1.5 text-left" onClick={() => { void pg.open(c.id).then(() => setOpen(false)).catch((e) => toast.error(e)); }}>
                  <span className="block truncate" title={c.title}>{c.title}</span>
                  <span className="block truncate text-[12px] text-[var(--muted)]">{fmtAgo(Date.parse(c.updated_at))} &middot; {c.models.join(", ")}</span>
                </button>
                <IconButton size="sm" label={`Delete ${c.title}`} icon={<Trash2 />} className="mr-1 opacity-0 group-hover:opacity-100 focus:opacity-100" onClick={() => setDeleting(c)} />
                <IconButton size="sm" label={`Export ${c.title}`} icon={<Download />} className="opacity-0 group-hover:opacity-100 focus:opacity-100" onClick={() => { void downloadAiContent(`/api/playground/conversations/${encodeURIComponent(c.id)}/export`, "conversation.md"); }} />
              </div>
            ))}
          </div>
        </div>
      </Popover>
      {deleting && (
        <Dialog title="Delete chat" onClose={() => setDeleting(null)} width={440}
          footer={<><Button onClick={() => setDeleting(null)}>Cancel</Button>
            <Button variant="danger" onClick={() => { void pg.deleteConversation(deleting.id).catch((e) => toast.error(e)).finally(() => setDeleting(null)); }}>Delete</Button></>}>
          Delete <b>{deleting.title}</b> and all its messages?
        </Dialog>
      )}
    </>
  );
}
