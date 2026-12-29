// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { Pencil } from "lucide-react";
import { Button, IconButton, Input, toast } from "@/components/shell";

/** The run name that becomes an input when the pencil is clicked. Lives inside the page title. `onSave` may throw; the failure is toasted and the field stays open. */
export function RunTitle({ value, onSave, disabled }: { value: string; onSave: (name: string) => Promise<void>; disabled?: boolean }) {
  const [editing, setEditing] = useState(false);
  const [text, setText] = useState(value);
  const [busy, setBusy] = useState(false);

  async function save() {
    const next = text.trim();
    if (!next || next === value) { setEditing(false); return; }
    setBusy(true);
    try { await onSave(next); setEditing(false); } catch (e) { toast.error(e); }
    setBusy(false);
  }

  if (!editing) {
    return (
      <span className="flex min-w-0 items-center gap-1">
        <span className="min-w-0 truncate" title={value}>{value}</span>
        {!disabled && <IconButton label="Rename run" icon={<Pencil />} size="sm" onClick={() => { setText(value); setEditing(true); }} />}
      </span>
    );
  }
  return (
    <span className="flex items-center gap-2 text-[13px] font-normal tracking-normal">
      <Input autoFocus aria-label="Run name" wrapperClassName="w-[min(420px,40vw)]" value={text} disabled={busy} onChange={(e) => setText(e.target.value)}
        onKeyDown={(e) => { if (e.key === "Enter") void save(); if (e.key === "Escape") setEditing(false); }} />
      <Button variant="primary" loading={busy} onClick={() => void save()}>Save</Button>
      <Button disabled={busy} onClick={() => setEditing(false)}>Cancel</Button>
    </span>
  );
}
