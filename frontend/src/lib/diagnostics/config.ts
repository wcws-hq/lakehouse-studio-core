// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import type { CaptureConfig, ClientConfig, ClientLimits } from "./types";

/** The line every notice shows (login footer, About, Settings > Privacy). The server's `notice` wins where a signed-in page has it. */
export const LOGGING_NOTICE = "Activity and errors are logged to help support and security. No passwords or data contents are recorded.";

const CONFIG_TIMEOUT_MS = 8000;

/** Until the server answers (or when it cannot): crashes and failed calls only, nothing that watches the user. */
const DEFAULT_CAPTURE: CaptureConfig = {
  errors: true, console_error: false, console_warn: false, api_5xx: true, api_4xx: false, api_4xx_ignore: [401, 403, 404, 409, 429],
  network: true, csp: true, longtask: false, longtask_ms: 200, slow_api: false, slow_api_ms: 3000, webgl: true, pageviews: false, breadcrumbs: true,
};
const DEFAULT_LIMITS: ClientLimits = { max_events_per_batch: 50, max_events_per_minute: 120, batch_interval_ms: 5000, max_batch_bytes: 60000 };

const DEFAULT_CONFIG: ClientConfig = {
  enabled: true, release: "unknown", config_version: 0, capture: DEFAULT_CAPTURE, ux_trail: false, opt_out_allowed: false, opted_out: false, limits: DEFAULT_LIMITS, notice: LOGGING_NOTICE,
};

type Record_ = Record<string, unknown>;
const isRecord = (v: unknown): v is Record_ => typeof v === "object" && v !== null && !Array.isArray(v);
const flag = (v: unknown, fallback: boolean): boolean => (typeof v === "boolean" ? v : fallback);
const bounded = (v: unknown, fallback: number, min: number, max: number): number => (typeof v === "number" && Number.isFinite(v) ? Math.min(max, Math.max(min, Math.round(v))) : fallback);

/** Validates a server answer field by field: a wrong type or a value out of range falls back to the safe default, so a bad answer can never break capture. */
function parseConfig(raw: unknown): ClientConfig | null {
  if (!isRecord(raw)) return null;
  const c: Record_ = isRecord(raw.capture) ? raw.capture : {};
  const l: Record_ = isRecord(raw.limits) ? raw.limits : {};
  const d = DEFAULT_CAPTURE;
  const ignore = Array.isArray(c.api_4xx_ignore) ? c.api_4xx_ignore.filter((s): s is number => Number.isInteger(s) && s >= 100 && s <= 599).slice(0, 20) : d.api_4xx_ignore;
  return {
    enabled: flag(raw.enabled, true),
    release: typeof raw.release === "string" && raw.release ? raw.release.slice(0, 64) : DEFAULT_CONFIG.release,
    config_version: bounded(raw.config_version, 0, 0, Number.MAX_SAFE_INTEGER),
    capture: {
      errors: flag(c.errors, d.errors), console_error: flag(c.console_error, d.console_error), console_warn: flag(c.console_warn, d.console_warn),
      api_5xx: flag(c.api_5xx, d.api_5xx), api_4xx: flag(c.api_4xx, d.api_4xx), api_4xx_ignore: ignore,
      network: flag(c.network, d.network), csp: flag(c.csp, d.csp), longtask: flag(c.longtask, d.longtask), longtask_ms: bounded(c.longtask_ms, d.longtask_ms, 50, 10_000),
      slow_api: flag(c.slow_api, d.slow_api), slow_api_ms: bounded(c.slow_api_ms, d.slow_api_ms, 100, 120_000),
      webgl: flag(c.webgl, d.webgl), pageviews: flag(c.pageviews, d.pageviews), breadcrumbs: flag(c.breadcrumbs, d.breadcrumbs),
    },
    ux_trail: flag(raw.ux_trail, false),
    opt_out_allowed: flag(raw.opt_out_allowed, false),
    opted_out: flag(raw.opted_out, false),
    limits: {
      max_events_per_batch: bounded(l.max_events_per_batch, DEFAULT_LIMITS.max_events_per_batch, 1, 50),
      max_events_per_minute: bounded(l.max_events_per_minute, DEFAULT_LIMITS.max_events_per_minute, 1, 600),
      batch_interval_ms: bounded(l.batch_interval_ms, DEFAULT_LIMITS.batch_interval_ms, 1000, 60_000),
      max_batch_bytes: bounded(l.max_batch_bytes, DEFAULT_LIMITS.max_batch_bytes, 4000, 64_000), // fetch keepalive allows 64 KB
    },
    notice: typeof raw.notice === "string" && raw.notice.trim() ? raw.notice.slice(0, 400) : LOGGING_NOTICE,
  };
}

export type ConfigState = { status: "idle" | "loading" | "ready" | "error"; config: ClientConfig };

let state: ConfigState = { status: "idle", config: DEFAULT_CONFIG };
const listeners = new Set<() => void>();
let inflight: Promise<void> | null = null;

function set(next: ConfigState): void {
  state = next;
  listeners.forEach((l) => l());
}

export function getConfigState(): ConfigState { return state; }
export function getConfig(): ClientConfig { return state.config; }
export function subscribeConfig(listener: () => void): () => void {
  listeners.add(listener);
  return () => { listeners.delete(listener); };
}

/** Back to the safe defaults (signed out): the next sign-in fetches its own configuration. */
export function resetConfig(): void {
  set({ status: "idle", config: DEFAULT_CONFIG });
}

/**
 * GET /api/diagnostics/client-config with its own fetch (never the `api()` helper: nothing here may report itself) and an explicit timeout.
 * Quiet by design: a failure keeps the previous configuration (the safe defaults at first) and is retried by the caller's timer.
 */
export function loadConfig(base: string): Promise<void> {
  if (inflight) return inflight;
  if (state.status !== "ready") set({ ...state, status: "loading" });
  const ctl = new AbortController();
  const timer = setTimeout(() => ctl.abort(), CONFIG_TIMEOUT_MS);
  inflight = (async () => {
    try {
      const res = await fetch(`${base}/api/diagnostics/client-config`, { credentials: "include", signal: ctl.signal, headers: { accept: "application/json" } });
      const parsed = res.ok ? parseConfig(await res.json()) : null;
      set(parsed ? { status: "ready", config: parsed } : { status: "error", config: state.config });
    } catch {
      set({ status: "error", config: state.config });
    } finally {
      clearTimeout(timer);
      inflight = null;
    }
  })();
  return inflight;
}
