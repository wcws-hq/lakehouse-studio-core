// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { Pencil, Plus, Send, Square } from "lucide-react";
import { Button, IconButton, TextArea, cx } from "@/components/shell";

const MAX_HEIGHT = 200;

function SystemPrompt({ value, onSave, disabled }: { value: string; onSave: (v: string) => void; disabled: boolean }) {
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState(value);
  const input = useRef<HTMLTextAreaElement>(null);
  useEffect(() => { if (editing) input.current?.focus(); }, [editing]);

  if (!editing) {
    return (
      <div className="flex min-h-10 items-center gap-2 border-b border-[var(--divider)] pl-4 pr-2">
        {value ? (
          <>
            <span className="shrink-0 text-[12px] font-semibold uppercase tracking-wide text-[var(--muted)]">System prompt</span>
            <span className="min-w-0 flex-1 truncate" title={value}>{value}</span>
            <IconButton size="sm" label="Edit system prompt" icon={<Pencil />} disabled={disabled} onClick={() => { setDraft(value); setEditing(true); }} />
          </>
        ) : (
          <button type="button" disabled={disabled} onClick={() => { setDraft(""); setEditing(true); }}
            className="inline-flex h-6 cursor-pointer items-center gap-1 rounded text-[var(--link)] hover:underline disabled:opacity-50"><Plus size={16} />Add system prompt</button>
        )}
      </div>
    );
  }
  const save = () => { onSave(draft.trim() ? draft : ""); setEditing(false); };
  return (
    <div className="flex flex-col gap-2 border-b border-[var(--divider)] px-4 py-3">
      <span className="text-[12px] font-semibold uppercase tracking-wide text-[var(--muted)]">System prompt</span>
      <TextArea ref={input} rows={Math.min(8, Math.max(2, draft.split("\n").length))} value={draft} placeholder="Optionally override the system prompt." aria-label="System prompt"
        onChange={(e) => setDraft(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === "Escape") { e.stopPropagation(); setEditing(false); }
          if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) { e.preventDefault(); save(); }
        }} />
      <div className="flex justify-end gap-2">
        <Button size="sm" variant="link" onClick={() => setDraft("")}>Reset</Button>
        <Button size="sm" onClick={() => setEditing(false)}>Cancel</Button>
        <Button size="sm" variant="primary" onClick={save}>Save</Button>
      </div>
    </div>
  );
}

/** System prompt row plus the message box: Enter sends, Shift+Enter adds a line, Escape stops a reply that is being written. */
export default function Composer({ value, onChange, onSend, onStop, streaming, blocked, systemPrompt, onSystemPrompt, sync, canSend }:
  { value: string; onChange: (v: string) => void; onSend: () => void; onStop: () => void; streaming: boolean; blocked: string | null; systemPrompt: string; onSystemPrompt: (v: string) => void;
    sync?: { checked: boolean; onChange: (v: boolean) => void }; canSend: boolean }) {
  const area = useRef<HTMLTextAreaElement>(null);
  useLayoutEffect(() => {
    const el = area.current;
    if (!el) return;
    el.style.height = "20px";
    el.style.height = `${Math.min(MAX_HEIGHT, el.scrollHeight)}px`;
  }, [value]);

  const ready = canSend && !!value.trim() && !blocked && !streaming;
  return (
    <div className="rounded-xl border border-[var(--control-border)] bg-[var(--surface-2)] transition-[border-color,box-shadow] focus-within:border-[var(--accent)] focus-within:shadow-[0_0_0_3px_var(--ring)]">
      <SystemPrompt value={systemPrompt} onSave={onSystemPrompt} disabled={streaming} />
      <form className="flex items-end gap-1 py-2 pl-4 pr-2" onSubmit={(e) => { e.preventDefault(); if (ready) onSend(); }}>
        <div className="flex min-h-8 min-w-0 flex-1 items-center">
          <textarea ref={area} rows={1} value={value} aria-label="Prompt Input" disabled={!!blocked} placeholder={blocked ?? "Start typing ..."}
            onChange={(e) => onChange(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) { e.preventDefault(); if (ready) onSend(); }
              if (e.key === "Escape" && streaming) { e.preventDefault(); onStop(); }
            }}
            className="block w-full resize-none bg-transparent leading-5 outline-none placeholder:text-[var(--faint)] disabled:cursor-not-allowed" />
        </div>
        {sync && (
          <label className="flex h-8 shrink-0 cursor-pointer items-center gap-2 text-[var(--muted)]">
            <input type="checkbox" aria-label="Sync Chats" checked={sync.checked} onChange={(e) => sync.onChange(e.target.checked)} className="size-4 accent-[var(--accent)]" />Sync
          </label>
        )}
        {streaming ? (
          <button type="button" aria-label="Stop" title="Stop (Esc)" onClick={onStop}
            className="inline-flex size-8 shrink-0 cursor-pointer items-center justify-center rounded-full border border-[var(--control-border)] bg-[var(--surface-3)] text-[var(--text)] hover:border-[var(--muted)]">
            <Square size={14} className="fill-current" />
          </button>
        ) : (
          <button type="submit" aria-label="Send" title="Send (Enter)" disabled={!ready}
            className={cx("inline-flex size-8 shrink-0 items-center justify-center rounded-full disabled:cursor-not-allowed", ready ? "ls-primary cursor-pointer" : "bg-[var(--surface-4)] text-[var(--faint)]")}>
            <Send size={15} />
          </button>
        )}
      </form>
    </div>
  );
}
