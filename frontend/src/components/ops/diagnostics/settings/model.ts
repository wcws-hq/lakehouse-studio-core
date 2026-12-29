// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import type { Settings } from "../types";

/** The part of Settings the form edits and saves with one PUT. ux_trail and stats have their own routes or are read-only. `dsn` is null while unchanged. */
export type Editable = Omit<Settings, "stats" | "ux_trail" | "forwarder"> & {
  forwarder: { enabled: boolean; min_level: string; dsn: string | null };
};
export function toEditable(s: Settings): Editable {
  return structuredClone({
    enabled: s.enabled, client: s.client, activity: s.activity, privacy: s.privacy, retention: s.retention, alerts: s.alerts,
    forwarder: { enabled: s.forwarder.enabled, min_level: s.forwarder.min_level, dsn: null },
  });
}

/** The PUT body: the edited sections, with the DSN only when the person typed or cleared it. */
export function toBody(e: Editable) {
  const { forwarder, ...rest } = e;
  return { ...rest, forwarder: { enabled: forwarder.enabled, min_level: forwarder.min_level, ...(forwarder.dsn === null ? null : { dsn: forwarder.dsn }) } };
}

/** Whole-number bounds the form checks before saving. The server stays the authority: its 422 messages replace these when they differ. */
export const LIMITS = {
  "client.longtask_ms": { min: 50, max: 60_000, unit: "ms" },
  "client.slow_api_ms": { min: 100, max: 600_000, unit: "ms" },
  "activity.validation_spike_per_minute": { min: 1, max: 100_000, unit: "per minute" },
  "retention.activity_days": { min: 1, max: 3650, unit: "days" },
  "retention.errors_days": { min: 1, max: 3650, unit: "days" },
  "retention.ux_trail_days": { min: 1, max: 3650, unit: "days" },
  "retention.reports_days": { min: 1, max: 3650, unit: "days" },
  "retention.max_storage_mb": { min: 16, max: 1_048_576, unit: "MB" },
  "alerts.error_spike.per_minute": { min: 1, max: 100_000, unit: "per minute" },
  "alerts.error_spike.window_minutes": { min: 1, max: 1440, unit: "minutes" },
  "alerts.background_streak.count": { min: 1, max: 1000, unit: "failures in a row" },
  "alerts.cooldown_minutes": { min: 0, max: 10_080, unit: "minutes" },
  "alerts.digest_minutes": { min: 0, max: 10_080, unit: "minutes, 0 is off" },
} as const;
export type LimitPath = keyof typeof LIMITS;

function valueAt(e: Editable, path: string): unknown {
  return path.split(".").reduce<unknown>((o, k) => (o as Record<string, unknown> | undefined)?.[k], e);
}

const METHOD_OK = /^[A-Z]+$/;

/** Field messages by dotted path (the same paths the server's 422 uses); empty when the draft is fine. */
export function validate(e: Editable): Record<string, string> {
  const out: Record<string, string> = {};
  for (const [path, { min, max }] of Object.entries(LIMITS)) {
    const v = valueAt(e, path);
    if (typeof v !== "number" || !Number.isInteger(v)) out[path] = "Enter a whole number.";
    else if (v < min || v > max) out[path] = `Use ${min.toLocaleString()} to ${max.toLocaleString()}.`;
  }
  e.activity.noise_rules.forEach((r, i) => {
    const p = `activity.noise_rules.${i}`;
    if (!METHOD_OK.test(r.method)) out[`${p}.method`] = "Pick a method.";
    if (!r.route.startsWith("/")) out[`${p}.route`] = "Start the route with /.";
    if (r.mode === "sample" && !(typeof r.rate === "number" && r.rate > 0 && r.rate <= 1)) out[`${p}.rate`] = "Use a share above 0 up to 1.";
  });
  if (e.forwarder.enabled && e.forwarder.dsn === "") out["forwarder.dsn"] = "Enter a DSN, or turn the forwarder off.";
  return out;
}
