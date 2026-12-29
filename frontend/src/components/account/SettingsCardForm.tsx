// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState, type ReactNode } from "react";
import { Button, Input } from "@/components/shell";
import type { AccountSettings } from "./SettingsTypes";

/** Sends only the changed keys. Throws the server's message (422 for a bad value) so the card can show it inline. */
export type SavePatch = (patch: Partial<AccountSettings>, message: string) => Promise<void>;

/**
 * Draft state for a card of settings: edits stay local until Save, only changed keys are sent, and a refusal from the server
 * (422) is kept in `error` next to the Save button. `saved` is the server value; the card is keyed so a reload resets it.
 */
export function useCardDraft<K extends keyof AccountSettings>(saved: Pick<AccountSettings, K>, keys: K[], save: SavePatch, message: string) {
  const [draft, setDraft] = useState<Pick<AccountSettings, K>>(saved);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const changed = keys.filter((k) => draft[k] !== saved[k]);
  async function submit() {
    if (changed.length === 0) return;
    setBusy(true);
    setError(null);
    const patch: Partial<AccountSettings> = {};
    for (const k of changed) (patch as Record<string, unknown>)[k] = draft[k];
    try { await save(patch, message); } catch (e) { setError(e instanceof Error ? e.message : String(e)); } finally { setBusy(false); }
  }
  return {
    draft, dirty: changed.length > 0, busy, error,
    set: <T extends K>(key: T, value: AccountSettings[T]) => { setDraft((d) => ({ ...d, [key]: value })); setError(null); },
    submit, reset: () => { setDraft(saved); setError(null); },
  };
}

/** Save and Discard buttons with the inline error of a failed save. */
export function SaveBar({ dirty, busy, error, onSave, onReset, label = "Save changes", canSave = true }: { dirty: boolean; busy: boolean; error: string | null; onSave: () => void; onReset: () => void; label?: string; canSave?: boolean }) {
  return (
    <div className="py-4">
      {error && <div role="alert" className="mb-3 rounded border border-[var(--err)] bg-[var(--err-bg)] px-3 py-2 text-[13px] text-[var(--err)]">{error}</div>}
      <div className="flex gap-2">
        <Button variant="primary" disabled={!dirty || !canSave} loading={busy} onClick={onSave}>{busy ? "Saving..." : label}</Button>
        <Button disabled={!dirty || busy} onClick={onReset}>Discard changes</Button>
      </div>
    </div>
  );
}

/** A labelled input row inside a settings card. */
export function FormRow({ label, hint, children, htmlFor }: { label: string; hint?: ReactNode; children: ReactNode; htmlFor?: string }) {
  return (
    <div className="grid grid-cols-1 gap-x-6 gap-y-1.5 border-b border-[var(--divider)] py-4 sm:grid-cols-[220px_minmax(0,1fr)]">
      <label htmlFor={htmlFor} className="pt-1.5 text-[13px] font-medium leading-5">{label}</label>
      <div className="min-w-0">
        {children}
        {hint && <div className="mt-1 text-[12px] leading-4 text-[var(--muted)]">{hint}</div>}
      </div>
    </div>
  );
}

/** Number box that keeps the text while typing and reports a number (or NaN while empty). */
export function NumberInput({ id, value, onChange, min, max, suffix, disabled }: { id: string; value: number; onChange: (n: number) => void; min: number; max: number; suffix?: string; disabled?: boolean }) {
  return (
    <span className="inline-flex items-center gap-2">
      <Input id={id} type="number" inputMode="numeric" min={min} max={max} value={Number.isNaN(value) ? "" : String(value)} disabled={disabled}
        onChange={(e) => onChange(e.target.value === "" ? Number.NaN : Number(e.target.value))} wrapperClassName="w-24" />
      {suffix && <span className="text-[var(--muted)]">{suffix}</span>}
    </span>
  );
}

