// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import type { ReactNode } from "react";
import { ArrowLeft, ArrowRight } from "lucide-react";
import { API } from "@/app/lib";
import { Toggle } from "@/components/admin/ui";
import { AUTH_INPUT } from "@/components/auth/authStyles";
import { Button } from "@/components/shell";

/** Fields match the sign-in page (44px); the shell default is 32px. */
export const CONTROL = AUTH_INPUT;
/** Buttons match the 44px sign-in controls. */
export const BUTTON = "h-11! rounded-lg! text-[14px] ls-auth-press";

export function StepHeader({ index, total, title, description }: { index: number; total: number; title: string; description: string }) {
  return (
    <header className="mb-5">
      <p className="text-[12px] font-medium uppercase tracking-[0.08em] text-[var(--faint)]">Step {index + 1} of {total}</p>
      <h2 tabIndex={-1} className="mt-1 text-[18px] font-semibold leading-7 tracking-[-0.02em] outline-none">{title}</h2>
      <p className="mt-1 text-[var(--muted)]">{description}</p>
    </header>
  );
}

/** A bordered group of related controls. */
export function Panel({ children, className }: { children: ReactNode; className?: string }) {
  return <div className={`rounded-lg border border-[var(--line)] bg-[var(--surface-1)] px-4 ${className ?? ""}`}>{children}</div>;
}

/** One setting: title and explanation on the left, the on/off switch on the right. */
export function SettingToggle({ title, description, checked, onChange, disabled, children }: {
  title: string; description: ReactNode; checked: boolean; onChange: (v: boolean) => void; disabled?: boolean; children?: ReactNode;
}) {
  return (
    <div className="flex items-start justify-between gap-6 border-b border-[var(--divider)] py-4 last:border-b-0">
      <div className="min-w-0">
        <div className="font-medium">{title}</div>
        <div className="text-[var(--muted)]">{description}</div>
        {children}
      </div>
      <div className="shrink-0 pt-0.5"><Toggle checked={checked} onChange={onChange} label={title} disabled={disabled} /></div>
    </div>
  );
}

/** Back on the left, the optional skip and the main action on the right. Wraps cleanly at 360px. */
export function StepFooter({ onBack, onSkip, onNext, nextLabel = "Continue", nextDisabled, busy, skipLabel = "Skip for now", skipDisabled, hint }: {
  onBack?: () => void; onSkip?: () => void; onNext?: () => void; nextLabel?: string; nextDisabled?: boolean; busy?: boolean; skipLabel?: string; skipDisabled?: boolean; hint?: ReactNode;
}) {
  return (
    <div className="mt-6 border-t border-[var(--divider)] pt-4">
      {hint && <p className="mb-3 text-[12px] text-[var(--muted)]">{hint}</p>}
      <div className="flex flex-wrap items-center gap-2">
        {onBack && <Button variant="ghost" className={`${BUTTON} px-3`} icon={<ArrowLeft />} disabled={busy} onClick={onBack}>Back</Button>}
        <span className="flex-1" />
        {onSkip && <Button variant="ghost" className={`${BUTTON} px-3`} disabled={busy || skipDisabled} onClick={onSkip}>{skipLabel}</Button>}
        {onNext && <Button variant="primary" className={`${BUTTON} px-5 font-semibold`} iconRight={<ArrowRight />} loading={busy} disabled={nextDisabled} onClick={onNext}>{nextLabel}</Button>}
      </div>
    </div>
  );
}

/**
 * Splits a server validation message (several problems are joined with "; ", usually as "field: problem") into messages per field
 * and whatever could not be matched to a field, so a 422 shows up under the control it belongs to.
 */
export function splitFieldErrors(message: string, keys: readonly string[]): { fields: Record<string, string>; general: string | null } {
  const fields: Record<string, string> = {};
  const general: string[] = [];
  for (const part of message.split("; ")) {
    const colon = /^([a-z_]+):\s*(.+)$/.exec(part);
    if (colon && keys.includes(colon[1])) { fields[colon[1]] = colon[2]; continue; }
    const named = keys.find((k) => part.startsWith(`${k} `));
    if (named) fields[named] = part;
    else general.push(part);
  }
  return { fields, general: general.length > 0 ? general.join("; ") : null };
}

/** Logo and other server paths come back relative to the API; an absolute URL is used as is. */
export function apiUrl(path: string): string {
  return /^https?:\/\//.test(path) ? path : `${API}${path}`;
}

/** Black or white, whichever is easier to read on the given #rrggbb background. */
export function textOn(hex: string): string {
  const n = parseInt(hex.slice(1), 16);
  const lin = (c: number) => { const s = c / 255; return s <= 0.03928 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4; };
  const lum = 0.2126 * lin((n >> 16) & 255) + 0.7152 * lin((n >> 8) & 255) + 0.0722 * lin(n & 255);
  return lum > 0.35 ? "black" : "white";
}

export const HEX = /^#[0-9a-f]{6}$/i;
