// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useId } from "react";
import { Chip } from "@/components/shell";
import { inputCls } from "../ui";
import type { ScopeCatalog, TokenPolicy } from "./scopes";

const CUSTOM = "custom";
const NONE = "none";

/** `mode` is a preset length in days ("90"), "custom" (see `custom`) or "none". */
export type ExpiryChoice = { mode: string; custom: string };

/** The policy default when it is one of the preset lengths, otherwise a custom length of that many days. */
export function defaultExpiry(catalog: ScopeCatalog, policy: TokenPolicy): ExpiryChoice {
  const days = String(policy.default_lifetime_days);
  return catalog.expiry_presets_days.map(String).includes(days) ? { mode: days, custom: "" } : { mode: CUSTOM, custom: days };
}

function customDays(choice: ExpiryChoice): number {
  return choice.custom.trim() === "" ? NaN : Number(choice.custom);
}

/** What is wrong with the chosen lifetime, or null when it is fine. */
export function expiryError(choice: ExpiryChoice, policy: TokenPolicy): string | null {
  if (choice.mode === NONE) return policy.allow_no_expiry ? null : "The token policy does not allow tokens without an expiry.";
  if (choice.mode !== CUSTOM) return Number(choice.mode) > policy.max_lifetime_days ? `The token policy allows at most ${policy.max_lifetime_days} days.` : null;
  const days = customDays(choice);
  if (!Number.isInteger(days) || days < 1) return "Enter a whole number of days, at least 1.";
  if (days > policy.max_lifetime_days) return `The token policy allows at most ${policy.max_lifetime_days} days.`;
  return null;
}

/** The lifetime part of a create or rotate request body. */
export function expiryBody(choice: ExpiryChoice): { lifetime_days: number } | { no_expiry: true } {
  if (choice.mode === NONE) return { no_expiry: true };
  return { lifetime_days: choice.mode === CUSTOM ? customDays(choice) : Number(choice.mode) };
}

/** Required choice of how long a token lives: preset lengths, a custom length and, when the policy allows, no expiry. */
export function ExpiryField({ catalog, policy, value, onChange }: { catalog: ScopeCatalog; policy: TokenPolicy; value: ExpiryChoice; onChange: (v: ExpiryChoice) => void }) {
  const labelId = useId();
  const error = expiryError(value, policy);
  return (
    <div>
      <div className="mb-1 text-[13px] font-semibold" id={labelId}>Expires</div>
      <div role="group" aria-labelledby={labelId} className="flex flex-wrap gap-2">
        {catalog.expiry_presets_days.map((d) => (
          <Chip key={d} selected={value.mode === String(d)} disabled={d > policy.max_lifetime_days} onClick={() => onChange({ ...value, mode: String(d) })}>{d} days</Chip>
        ))}
        <Chip selected={value.mode === CUSTOM} onClick={() => onChange({ ...value, mode: CUSTOM })}>Custom</Chip>
        {policy.allow_no_expiry && <Chip selected={value.mode === NONE} onClick={() => onChange({ ...value, mode: NONE })}>No expiry</Chip>}
      </div>
      {value.mode === CUSTOM && (
        <label className="mt-2 flex items-center gap-2 text-[13px]">
          <span>Days</span>
          <input className={`${inputCls} w-28`} type="number" min={1} max={policy.max_lifetime_days} value={value.custom} aria-label="Custom lifetime in days"
            onChange={(e) => onChange({ ...value, custom: e.target.value })} />
          <span className="text-xs text-[var(--muted)]">At most {policy.max_lifetime_days} days.</span>
        </label>
      )}
      {value.mode === NONE && (
        <p className="mt-2 text-xs text-[var(--warn)]">A token without an expiry stays valid until someone revokes it. If it leaks, it keeps working. Prefer a lifetime and rotate the token.</p>
      )}
      {error && <p role="alert" className="mt-1 text-xs text-[var(--err)]">{error}</p>}
    </div>
  );
}
