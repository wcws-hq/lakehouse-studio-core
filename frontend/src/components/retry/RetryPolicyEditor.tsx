// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Input, Select } from "@/components/shell";

export type RetryOptions = { initial_delay_seconds: number; backoff_multiplier: number; max_delay_seconds: number; jitter: boolean; retry_on: "transient" | "all"; retry_on_timeout: boolean };
/** `max_attempts` counts every attempt, including the first. */
export type RetryPolicy = RetryOptions & { max_attempts: number };

export const MAX_ATTEMPTS = 10;
export const MAX_DELAY_SECONDS = 3600;
const MAX_MULTIPLIER = 10;

export const DEFAULT_RETRY: RetryPolicy = { max_attempts: 3, initial_delay_seconds: 30, backoff_multiplier: 2, max_delay_seconds: MAX_DELAY_SECONDS, jitter: true, retry_on: "transient", retry_on_timeout: true };

const BACKOFF_PRESETS: { value: number; label: string }[] = [
  { value: 1, label: "Fixed delay (x1)" },
  { value: 2, label: "Doubling (x2)" },
  { value: 3, label: "Tripling (x3)" },
];

/** 45s, 90s, 120s, 3m, 2m 30s, 1h, 1h 30m. */
function fmtSeconds(s: number): string {
  if (s <= 120) return `${Math.round(s)}s`;
  const total = Math.round(s);
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const sec = total % 60;
  if (h > 0) return m ? `${h}h ${m}m` : `${h}h`;
  return sec ? `${m}m ${sec}s` : `${m}m`;
}

/** Wait before retry `n` (1 for the first retry), before jitter. */
const delayBefore = (p: RetryPolicy, n: number) => Math.min(p.initial_delay_seconds * p.backoff_multiplier ** (n - 1), p.max_delay_seconds);

/** Plain-language description of the policy, for example "Retries up to 3 times, waiting 30s, 60s, 120s with jitter." */
export function retrySummary(p: RetryPolicy): string {
  // A number typed into the field can be anything on its way (99999999, 10^10): describe at most the retries the server accepts, never build a list that long.
  const retries = Math.min(Math.floor(p.max_attempts) - 1, MAX_ATTEMPTS - 1);
  if (!(retries >= 1)) return "Does not retry.";
  const delays = Array.from({ length: retries }, (_, i) => delayBefore(p, i + 1));
  let wait: string;
  if (delays.every((d) => d === 0)) wait = "retrying immediately";
  else if (p.backoff_multiplier === 1 || delays.every((d) => d === delays[0])) wait = `waiting ${fmtSeconds(delays[0])} each time`;
  else if (delays.length > 4) wait = `waiting ${delays.slice(0, 4).map(fmtSeconds).join(", ")}, up to ${fmtSeconds(delays[delays.length - 1])}`;
  else wait = `waiting ${delays.map(fmtSeconds).join(", ")}`;
  const jitter = p.jitter && delays.some((d) => d > 0) ? " with jitter" : "";
  const which = p.retry_on === "all"
    ? " Retries every error."
    : " Retries only temporary errors such as network failures, timeouts, server errors and rate limits.";
  const timeout = p.retry_on_timeout ? "" : " An attempt that times out is not retried.";
  return `Retries up to ${retries} ${retries === 1 ? "time" : "times"}, ${wait}${jitter}.${which}${timeout}`;
}

const isWhole = (n: number) => Number.isInteger(n);

/** Problems the server would reject; empty when the policy is valid. `unit` words the count as the field shows it: attempts (1 to 10) or retries (0 to 9). */
export function retryErrors(p: RetryPolicy, unit: "attempts" | "retries" = "attempts"): string[] {
  const errors: string[] = [];
  if (!isWhole(p.max_attempts) || p.max_attempts < 1 || p.max_attempts > MAX_ATTEMPTS) errors.push(unit === "retries" ? `Retries must be a whole number from 0 to ${MAX_ATTEMPTS - 1}.` : `Attempts must be a whole number from 1 to ${MAX_ATTEMPTS}.`);
  if (!isWhole(p.initial_delay_seconds) || p.initial_delay_seconds < 0 || p.initial_delay_seconds > MAX_DELAY_SECONDS) errors.push(`Initial delay must be a whole number of seconds from 0 to ${MAX_DELAY_SECONDS}.`);
  if (!Number.isFinite(p.backoff_multiplier) || p.backoff_multiplier < 1 || p.backoff_multiplier > MAX_MULTIPLIER) errors.push(`Backoff multiplier must be between 1 and ${MAX_MULTIPLIER}.`);
  if (!isWhole(p.max_delay_seconds) || p.max_delay_seconds < 0 || p.max_delay_seconds > MAX_DELAY_SECONDS) errors.push(`Maximum delay must be a whole number of seconds from 0 to ${MAX_DELAY_SECONDS}.`);
  else if (p.max_delay_seconds < p.initial_delay_seconds) errors.push("Maximum delay must be at least the initial delay.");
  return errors;
}

const num = (raw: string) => (raw === "" ? 0 : Number(raw));

function Row({ label, hint, children }: { label: string; hint?: string; children: React.ReactNode }) {
  return (
    <div className="grid grid-cols-[160px_minmax(0,1fr)] items-start gap-x-3">
      <div className="pt-[7px] leading-[18px]">{label}</div>
      <div className="min-w-0">
        {children}
        {hint && <div className="mt-1 text-[12px] leading-4 text-[var(--muted)]">{hint}</div>}
      </div>
    </div>
  );
}

/** Controlled editor of a retry policy. `unit` "retries" shows the count as retries (attempts minus one). */
export function RetryPolicyEditor({ value, onChange, unit = "attempts", showTimeoutToggle, idPrefix = "retry", disabled }: {
  value: RetryPolicy; onChange: (next: RetryPolicy) => void; unit?: "attempts" | "retries"; showTimeoutToggle?: boolean; idPrefix?: string; disabled?: boolean;
}) {
  const set = (patch: Partial<RetryPolicy>) => onChange({ ...value, ...patch });
  const retriesUnit = unit === "retries";
  const offset = retriesUnit ? 1 : 0;
  const count = value.max_attempts - offset;
  const single = value.max_attempts <= 1;
  const errors = retryErrors(value, unit);
  const invalidDelay = !isWhole(value.initial_delay_seconds) || value.initial_delay_seconds < 0 || value.initial_delay_seconds > MAX_DELAY_SECONDS;
  const invalidMax = !isWhole(value.max_delay_seconds) || value.max_delay_seconds < 0 || value.max_delay_seconds > MAX_DELAY_SECONDS || value.max_delay_seconds < value.initial_delay_seconds;
  const presets = BACKOFF_PRESETS.some((b) => b.value === value.backoff_multiplier)
    ? BACKOFF_PRESETS
    : [...BACKOFF_PRESETS, { value: value.backoff_multiplier, label: `Custom (x${value.backoff_multiplier})` }];
  const fieldsOff = disabled || single;

  return (
    <div className="space-y-2">
      <Row label={retriesUnit ? "Retries" : "Maximum attempts"} hint={retriesUnit ? "Extra attempts after the first one fails (0 to 9)." : "Total attempts including the first (1 to 10)."}>
        <Input id={`${idPrefix}-count`} type="number" min={1 - offset} max={MAX_ATTEMPTS - offset} step={1} wrapperClassName="w-28" disabled={disabled}
          aria-label={retriesUnit ? "Retries" : "Maximum attempts"} value={count}
          onChange={(e) => set({ max_attempts: num(e.target.value) + offset })} />
      </Row>
      <Row label="Initial delay" hint="Seconds to wait before the first retry.">
        <Input id={`${idPrefix}-initial`} type="number" min={0} max={MAX_DELAY_SECONDS} step={1} wrapperClassName="w-28" disabled={fieldsOff} invalid={!single && invalidDelay}
          aria-label="Initial delay in seconds" value={value.initial_delay_seconds} onChange={(e) => set({ initial_delay_seconds: num(e.target.value) })} />
      </Row>
      <Row label="Backoff" hint="How much longer each wait is than the one before.">
        <Select<string> className="w-full max-w-[240px]" aria-label="Backoff" disabled={fieldsOff} value={String(value.backoff_multiplier)}
          onChange={(v) => set({ backoff_multiplier: Number(v) })} options={presets.map((b) => ({ value: String(b.value), label: b.label }))} />
      </Row>
      <Row label="Maximum delay" hint="Seconds; no wait is ever longer than this.">
        <Input id={`${idPrefix}-max`} type="number" min={0} max={MAX_DELAY_SECONDS} step={1} wrapperClassName="w-28" disabled={fieldsOff} invalid={!single && invalidMax}
          aria-label="Maximum delay in seconds" value={value.max_delay_seconds} onChange={(e) => set({ max_delay_seconds: num(e.target.value) })} />
      </Row>
      <Row label="Jitter">
        <label className="flex h-8 cursor-pointer items-center gap-2">
          <input id={`${idPrefix}-jitter`} type="checkbox" className="size-4 accent-[var(--accent)]" disabled={fieldsOff} checked={value.jitter} onChange={(e) => set({ jitter: e.target.checked })} />
          Add random jitter
        </label>
        <div className="text-[12px] leading-4 text-[var(--muted)]">Varies each wait by up to 25% so many failures do not retry at the same moment.</div>
      </Row>
      <Row label="Retry on">
        <Select<"transient" | "all"> className="w-full max-w-[240px]" aria-label="Retry on" disabled={fieldsOff} value={value.retry_on} onChange={(retry_on) => set({ retry_on })}
          options={[
            { value: "transient", label: "Temporary errors only", description: "Network, timeouts, server errors, rate limits" },
            { value: "all", label: "Every error", description: "Everything except a cancel" },
          ]} />
      </Row>
      {showTimeoutToggle && (
        <Row label="Timeouts">
          <label className="flex h-8 cursor-pointer items-center gap-2">
            <input id={`${idPrefix}-timeout`} type="checkbox" className="size-4 accent-[var(--accent)]" disabled={fieldsOff} checked={value.retry_on_timeout} onChange={(e) => set({ retry_on_timeout: e.target.checked })} />
            Retry an attempt that times out
          </label>
        </Row>
      )}
      <div className="text-[12px] leading-4 text-[var(--muted)]">{retrySummary(value)}</div>
      {errors.map((m) => <div key={m} className="text-[12px] text-[var(--err)]">{m}</div>)}
    </div>
  );
}
