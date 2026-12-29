// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { User } from "lucide-react";
import { useEffect, useId, useState, type KeyboardEvent } from "react";
import { api } from "@/app/lib";
import { Input, Spinner, cx } from "@/components/shell";
import { useDebounced } from "./api";

export type PickedUser = { id: string; name: string; username: string };

const MIN_CHARS = 2;
const LIMIT = 8;

type Found = { q: string; items: PickedUser[]; error: string | null };

/**
 * Search box over the directory (GET /api/directory/principals?q=&limit=, at least 2 characters). Choosing a row calls `onPick` and clears the box.
 * Keyboard: arrows move, Enter picks, Escape closes.
 */
export function UserPicker({ onPick, disabled, label, placeholder = "Search people by name or username", className }:
  { onPick: (u: PickedUser) => void; disabled?: boolean; label: string; placeholder?: string; className?: string }) {
  const [text, setText] = useState("");
  const [open, setOpen] = useState(false);
  const [cursor, setCursor] = useState(0);
  const [found, setFound] = useState<Found | null>(null);
  const q = useDebounced(text.trim(), 250);
  const listId = useId();
  const active = q.length >= MIN_CHARS;

  useEffect(() => {
    if (!active) return;
    let alive = true;
    api<PickedUser[] | { items: PickedUser[] }>(`/api/directory/principals?q=${encodeURIComponent(q)}&limit=${LIMIT}`, { signal: AbortSignal.timeout(15_000) })
      .then((r) => { if (alive) setFound({ q, items: Array.isArray(r) ? r : r.items, error: null }); })
      .catch((e: Error) => { if (alive) setFound({ q, items: [], error: e.message }); });
    return () => { alive = false; };
  }, [q, active]);

  const current = active && found?.q === q ? found : null;
  const items = current?.items ?? [];
  const waiting = text.trim().length >= MIN_CHARS && (!active || !current || q !== text.trim());
  const choose = (u: PickedUser) => { onPick(u); setText(""); setOpen(false); setCursor(0); };
  const keys = (e: KeyboardEvent) => {
    if (e.key === "ArrowDown") { e.preventDefault(); setOpen(true); setCursor((c) => Math.min(items.length - 1, c + 1)); }
    else if (e.key === "ArrowUp") { e.preventDefault(); setCursor((c) => Math.max(0, c - 1)); }
    else if (e.key === "Enter" && open && items[cursor]) { e.preventDefault(); choose(items[cursor]); }
    else if (e.key === "Escape" && open) { e.stopPropagation(); setOpen(false); }
  };
  const showList = open && text.trim().length >= MIN_CHARS;

  return (
    <div className={cx("relative", className)} onBlur={(e) => { if (!e.currentTarget.contains(e.relatedTarget)) setOpen(false); }}>
      <Input value={text} disabled={disabled} placeholder={placeholder} aria-label={label} role="combobox" aria-expanded={showList} aria-controls={listId} aria-autocomplete="list"
        wrapperClassName="w-full" leading={<User />} trailing={waiting ? <Spinner size={14} /> : null} autoComplete="off"
        onChange={(e) => { setText(e.target.value); setOpen(true); setCursor(0); }} onFocus={() => setOpen(true)} onKeyDown={keys} />
      {showList && (
        <div id={listId} role="listbox" aria-label={`${label} results`} className="absolute inset-x-0 top-full z-20 mt-1 max-h-64 overflow-auto rounded-lg border border-[var(--line-strong)] bg-[var(--panel)] p-1 shadow-[var(--shadow-menu)]">
          {current?.error && <div className="px-3 py-2 text-[var(--err)]">Search failed: {current.error}</div>}
          {!current?.error && current && items.length === 0 && <div className="px-3 py-2 text-[var(--muted)]">No one matches {`"${q}"`}.</div>}
          {!current && <div className="px-3 py-2 text-[var(--muted)]">Searching...</div>}
          {items.map((u, i) => (
            <div key={u.id} role="option" aria-selected={i === cursor} tabIndex={-1} onMouseEnter={() => setCursor(i)} onMouseDown={(e) => e.preventDefault()} onClick={() => choose(u)}
              className={cx("flex cursor-pointer items-baseline gap-2 rounded-md px-2.5 py-1.5", i === cursor && "bg-[var(--hover)]")}>
              <span className="truncate font-medium">{u.name || u.username}</span>
              <span className="truncate text-[12px] text-[var(--muted)]">{u.username}</span>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
