// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { KeyRound } from "lucide-react";
import { useRef, useState } from "react";
import { api } from "@/app/lib";
import { IconButton, Popover, Spinner } from "@/components/shell";

export type UsableSecret = { id: string; scope: "workspace" | "env" | "user"; key: string; reference: string; description: string };

const SCOPE_LABEL: Record<UsableSecret["scope"], string> = { workspace: "Workspace", env: "Environment", user: "Personal" };

/**
 * Button that lists the secrets the signed-in person may use in a run and hands the chosen reference text, for example
 * `{{secrets/env/db_password}}`, to `onPick`. Only the reference is inserted; the value never reaches the browser.
 */
export function SecretReferencePicker({ onPick, label = "Insert secret reference" }: { onPick: (reference: string) => void; label?: string }) {
  const [open, setOpen] = useState(false);
  const [items, setItems] = useState<UsableSecret[] | null>(null);
  const anchor = useRef<HTMLSpanElement>(null);

  async function toggle() {
    if (open) { setOpen(false); return; }
    setOpen(true);
    setItems(null);
    try {
      setItems((await api<{ items: UsableSecret[] }>("/api/secrets?usable=true")).items);
    } catch {
      setItems([]);
    }
  }

  return (
    <>
      <span ref={anchor} className="inline-flex">
        <IconButton label={label} icon={<KeyRound />} active={open} onClick={() => void toggle()} />
      </span>
      <Popover anchorRef={anchor} open={open} onClose={() => setOpen(false)} align="end" className="max-h-[320px] w-[320px] overflow-auto p-1">
        {items === null && <div className="flex items-center gap-2 px-3 py-2 text-[var(--muted)]"><Spinner size={14} />Loading secrets</div>}
        {items !== null && items.length === 0 && (
          <div className="px-3 py-2 text-[var(--muted)]">No secret is available to you. Create one under Settings, Secrets, or ask for access.</div>
        )}
        {items?.map((s) => (
          <button key={s.id} type="button" onClick={() => { onPick(s.reference); setOpen(false); }}
            className="flex w-full cursor-pointer flex-col rounded-md px-3 py-1.5 text-left hover:bg-[var(--hover)]">
            <span className="mono truncate">{s.key}</span>
            <span className="truncate text-[12px] text-[var(--muted)]">{SCOPE_LABEL[s.scope]}{s.description ? `, ${s.description}` : ""}</span>
          </button>
        ))}
      </Popover>
    </>
  );
}
