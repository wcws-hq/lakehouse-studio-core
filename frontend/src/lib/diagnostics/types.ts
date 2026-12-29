// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

/** Wire types of the diagnostics API (POST /api/diagnostics/client-events, GET /api/diagnostics/client-config, POST /api/diagnostics/reports). */

export type EventType = "error" | "unhandledrejection" | "boundary" | "console" | "api_error" | "network" | "timeout" | "csp" | "longtask" | "slow_api" | "webgl" | "pageview" | "action";
export type EventLevel = "error" | "warning";
export type BreadcrumbType = "nav" | "click" | "key" | "api" | "toast" | "dialog" | "flag" | "console";

export type BreadcrumbData = { method?: string; route?: string; status?: number; duration_ms?: number; trace_id?: string };
export type Breadcrumb = { ts: number; type: BreadcrumbType; message: string; data?: BreadcrumbData };

export type ApiInfo = { method: string; route: string; status: number; duration_ms: number };
export type EventExtra = Record<string, string | number>;

export type DiagEvent = {
  id: string;
  ts: number;
  type: EventType;
  level: EventLevel;
  message: string;
  stack: string | null;
  route: string;
  release: string;
  theme: string;
  viewport: string;
  browser: string;
  os: string;
  online: boolean;
  trace_id: string | null;
  request_id: string | null;
  api: ApiInfo | null;
  breadcrumbs: Breadcrumb[];
  extra: EventExtra;
};

export type CaptureConfig = {
  errors: boolean;
  console_error: boolean;
  console_warn: boolean;
  api_5xx: boolean;
  api_4xx: boolean;
  api_4xx_ignore: number[];
  network: boolean;
  csp: boolean;
  longtask: boolean;
  longtask_ms: number;
  slow_api: boolean;
  slow_api_ms: number;
  webgl: boolean;
  pageviews: boolean;
  breadcrumbs: boolean;
};

export type ClientLimits = { max_events_per_batch: number; max_events_per_minute: number; batch_interval_ms: number; max_batch_bytes: number };

export type ClientConfig = {
  enabled: boolean;
  release: string;
  config_version: number;
  capture: CaptureConfig;
  /** The full UX trail is on for this user: `action` events are sent. */
  ux_trail: boolean;
  opt_out_allowed: boolean;
  /** The user opted out: nothing is captured. */
  opted_out: boolean;
  limits: ClientLimits;
  notice: string;
};

export type IngestResponse = { accepted: number; dropped: number; reason: "disabled" | "rate_limited" | "opted_out" | null; retry_after: number | null; config_version: number };

/** Who is looking: before the session is known only crashes are kept, signed out visitors send crashes only, signed in people send everything the config allows. */
export type DiagMode = "pending" | "anonymous" | "user";
