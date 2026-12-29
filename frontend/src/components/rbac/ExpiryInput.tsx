// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { Chip, Input } from "@/components/shell";

export type Expiry = { mode: "never" | "date" | "days"; date: string; days: string };
export const NO_EXPIRY: Expiry = { mode: "never", date: "", days: "30" };

/** What is wrong with the choice, or null. */
export function expiryProblem(e: Expiry): string | null {
  if (e.mode === "date") {
    if (!e.date) return "Pick an expiry date.";
    if (new Date(`${e.date}T23:59:59`).getTime() <= Date.now()) return "The expiry date must be in the future.";
  }
  if (e.mode === "days" && !(Number.isInteger(Number(e.days)) && Number(e.days) >= 1 && Number(e.days) <= 3650)) return "Enter a whole number of days from 1 to 3650.";
  return null;
}

/** The expiry part of a create request: an ISO time, a number of days, or nothing. */
export function expiryBody(e: Expiry): { expires_at?: string; days?: number } {
  if (e.mode === "date") return { expires_at: new Date(`${e.date}T23:59:59`).toISOString() };
  if (e.mode === "days") return { days: Number(e.days) };
  return {};
}

/** The same choice for an edit: clearing is explicit. */
export function expiryPatch(e: Expiry): { expires_at?: string; days?: number; clear_expiry?: boolean } {
  return e.mode === "never" ? { clear_expiry: true } : expiryBody(e);
}

/** Never, on a date, or after N days. `maxDays` is the workspace cap for administrative roles (0 means none). */
export function ExpiryInput({ value, onChange, maxDays }: { value: Expiry; onChange: (e: Expiry) => void; maxDays?: number }) {
  const problem = expiryProblem(value);
  const [tomorrow] = useState(() => new Date(Date.now() + 86400000).toISOString().slice(0, 10));
  return (
    <div>
      <div role="group" aria-label="Expiry" className="flex flex-wrap items-center gap-2">
        <Chip selected={value.mode === "never"} onClick={() => onChange({ ...value, mode: "never" })}>Never</Chip>
        <Chip selected={value.mode === "date"} onClick={() => onChange({ ...value, mode: "date" })}>On a date</Chip>
        <Chip selected={value.mode === "days"} onClick={() => onChange({ ...value, mode: "days" })}>After N days</Chip>
        {value.mode === "date" && <input type="date" aria-label="Expiry date" min={tomorrow} value={value.date} onChange={(e) => onChange({ ...value, date: e.target.value })}
          className="h-8 rounded border border-[var(--control-border)] bg-[var(--surface-2)] px-2 text-[13px] text-[var(--text)] outline-none focus:border-[var(--accent)]" />}
        {value.mode === "days" && <Input aria-label="Days until expiry" type="number" min={1} max={3650} value={value.days} wrapperClassName="w-24" onChange={(e) => onChange({ ...value, days: e.target.value })} />}
      </div>
      {problem && <p role="alert" className="mt-1 text-[12px] text-[var(--err)]">{problem}</p>}
      {!!maxDays && <p className="mt-1 text-[12px] text-[var(--muted)]">Administrative roles expire after at most {maxDays} days.</p>}
    </div>
  );
}
