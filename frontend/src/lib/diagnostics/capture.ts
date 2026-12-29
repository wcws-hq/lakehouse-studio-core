// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { addBreadcrumb, installDomBreadcrumbs, recentBreadcrumbs, setBreadcrumbsRecording } from "./breadcrumbs";
import { getConfig, getConfigState, loadConfig, resetConfig, subscribeConfig } from "./config";
import { readEnv, randomId, type Env } from "./env";
import { createPollFilter } from "./polling";
import { apiRouteTemplate, routeTemplate } from "./route";
import { MAX_CRUMB, MAX_MESSAGE, scrub, trimStack } from "./scrub";
import { adoptStoredEvents, dropQueued, enqueue, flushOnHide, installTransportListeners, isPending, setTransportReady, startTransport } from "./transport";
import type { ApiInfo, Breadcrumb, BreadcrumbType, DiagEvent, DiagMode, EventExtra, EventLevel, EventType } from "./types";

/**
 * Every event is created here (`buildEvent`) and nowhere else, so the privacy rules are enforced in one place: messages and stacks are scrubbed,
 * the route is a template, breadcrumbs are accessible names only, and nothing but small strings and numbers can ride in `extra`.
 * Hooks never throw into the app (each is wrapped), never block, and never report failures of the diagnostics endpoints themselves.
 * Signed out visitors send crashes only (error, unhandledrejection, boundary, csp, webgl), at a stricter rate, with no breadcrumbs.
 */

const DEDUPE_WINDOW_MS = 60_000;
const ANON_PER_MINUTE = 10;
const CONFIG_REFRESH_MS = 10 * 60_000;
const LONGTASK_GAP_MS = 10_000;
const MAX_EARLY = 20;
const MAX_EXTRA_KEYS = 12;

const ERROR_CLASS: ReadonlySet<EventType> = new Set<EventType>(["error", "unhandledrejection", "boundary", "console", "api_error", "network", "timeout", "csp", "webgl"]);
const ANONYMOUS_TYPES: ReadonlySet<EventType> = new Set<EventType>(["error", "unhandledrejection", "boundary", "csp", "webgl"]);
const QUIET_TYPES: ReadonlySet<EventType> = new Set<EventType>(["pageview", "action", "longtask", "slow_api", "console"]); // dropped first when the budget runs low
const NOISE = /^(?:script error\.?|resizeobserver loop (?:limit exceeded|completed with undelivered notifications)\.?)$/i;

type EventInput = {
  type: EventType;
  level?: EventLevel;
  message: string;
  stack?: string | null;
  traceId?: string | null;
  requestId?: string | null;
  api?: ApiInfo | null;
  extra?: Record<string, unknown>;
};
type BuildContext = { route: string; release: string; env: Env; breadcrumbs: Breadcrumb[] };

const TRACE_ID = /^[0-9a-f]{32}$/i; // the server ignores anything else
const REQUEST_ID = /^[A-Za-z0-9._-]{8,64}$/;

function cleanExtra(extra: Record<string, unknown> | undefined): EventExtra {
  const out: EventExtra = {};
  if (!extra) return out;
  for (const [key, value] of Object.entries(extra).slice(0, MAX_EXTRA_KEYS)) {
    if (!/^[a-z_]{1,30}$/.test(key)) continue; // the server accepts these keys and string or number values only
    if (typeof value === "string") out[key] = scrub(value, 200);
    else if (typeof value === "number" && Number.isFinite(value)) out[key] = value;
  }
  return out;
}

function cleanApi(api: ApiInfo): ApiInfo {
  return { method: api.method.toUpperCase().slice(0, 10), route: apiRouteTemplate(api.route), status: Math.trunc(api.status), duration_ms: Math.max(0, Math.round(api.duration_ms)) };
}

/** The only constructor of events. Everything that leaves the browser as diagnostics passes through here. */
function buildEvent(input: EventInput, ctx: BuildContext): DiagEvent {
  const route = routeTemplate(ctx.route);
  const level: EventLevel = input.level ?? (ERROR_CLASS.has(input.type) ? "error" : "warning");
  return {
    id: randomId(24),
    ts: Date.now(),
    type: input.type,
    level,
    message: scrub(input.message, MAX_MESSAGE) || input.type,
    stack: trimStack(input.stack),
    route,
    release: ctx.release,
    theme: ctx.env.theme,
    viewport: ctx.env.viewport,
    browser: ctx.env.browser,
    os: ctx.env.os,
    online: ctx.env.online,
    trace_id: input.traceId && TRACE_ID.test(input.traceId) ? input.traceId : null,
    request_id: input.requestId && REQUEST_ID.test(input.requestId) ? input.requestId : null,
    api: input.api ? cleanApi(input.api) : null,
    breadcrumbs: ERROR_CLASS.has(input.type) ? ctx.breadcrumbs.slice(-50).map((c) => (c.data ? { ts: c.ts, type: c.type, message: scrub(c.message, MAX_CRUMB), data: c.data } : { ts: c.ts, type: c.type, message: scrub(c.message, MAX_CRUMB) })) : [],
    extra: cleanExtra(input.extra),
  };
}

// ---------------------------------------------------------------------------------------------------------------- state

let mode: DiagMode = "pending";
let started = false;
let wantedAuth: boolean | null = null;
let halted = false;
let base = "";
let currentRoute = "/";
let early: { input: EventInput; at: number }[] = [];
let userHooks: (() => void)[] = [];
let refreshTimer: ReturnType<typeof setInterval> | undefined;
let unsubscribeConfig: (() => void) | null = null;
let removeTransportListeners: (() => void) | null = null;
let lastLongtask = 0;
let lastTrace: { id: string; at: number } | null = null;
let lastFailedTrace: { id: string; at: number } | null = null;
let inConsole = false;
let pollFilter = createPollFilter(); // new with every session mode, because the breadcrumb buffer starts empty then

const stamps: number[] = [];
const seen = new Map<string, { at: number; count: number; suppressed: number; event: DiagEvent }>();
const captured = new WeakSet<object>();

function fingerprint(ev: DiagEvent): string {
  const frame = ev.stack?.split("\n").find((l) => l.startsWith("at ")) ?? "";
  const api = ev.api ? `${ev.api.method} ${ev.api.route} ${ev.api.status}` : "";
  return `${ev.type}|${ev.route}|${api}|${ev.message.slice(0, 160)}|${frame}`;
}

/** A repeat within a minute adds to the count on the first event while it still waits to be sent; once sent, repeats are counted and reported with the next one. */
function collapsed(ev: DiagEvent, fp: string): boolean {
  const hit = seen.get(fp);
  if (hit && ev.ts - hit.at < DEDUPE_WINDOW_MS) {
    hit.count++;
    if (isPending(hit.event)) hit.event.extra.count = hit.count;
    else hit.suppressed++;
    return true;
  }
  if (hit && hit.suppressed > 0) ev.extra.collapsed = hit.suppressed;
  if (seen.size > 200) for (const [key, value] of seen) if (ev.ts - value.at >= DEDUPE_WINDOW_MS) seen.delete(key);
  seen.set(fp, { at: ev.ts, count: 1, suppressed: 0, event: ev });
  return false;
}

/** At most the configured events per minute (10 for signed out visitors) leave this tab, counted in a sliding window; the quiet kinds yield first. */
function withinBudget(ev: DiagEvent): boolean {
  const limit = mode === "anonymous" ? ANON_PER_MINUTE : getConfig().limits.max_events_per_minute;
  while (stamps.length > 0 && ev.ts - stamps[0] >= 60_000) stamps.shift();
  if (stamps.length >= (QUIET_TYPES.has(ev.type) ? Math.floor(limit * 0.8) : limit)) return false;
  stamps.push(ev.ts);
  return true;
}

function allowed(type: EventType, level: EventLevel): boolean {
  const cfg = getConfig();
  if (halted || !cfg.enabled || cfg.opted_out) return false;
  if (mode === "anonymous") return ANONYMOUS_TYPES.has(type) && cfg.capture.errors;
  const c = cfg.capture;
  switch (type) {
    case "error": case "unhandledrejection": case "boundary": return c.errors;
    case "console": return level === "warning" ? c.console_warn : c.console_error;
    case "network": case "timeout": return c.network;
    case "csp": return c.csp;
    case "longtask": return c.longtask;
    case "webgl": return c.webgl;
    case "pageview": return c.pageviews;
    case "action": return cfg.ux_trail;
    case "api_error": case "slow_api": return true; // decided per call (status and duration) before they get here
  }
}

function emit(input: EventInput): DiagEvent | null {
  const level: EventLevel = input.level ?? (ERROR_CLASS.has(input.type) ? "error" : "warning");
  if (mode === "pending") {
    if (ANONYMOUS_TYPES.has(input.type) && early.length < MAX_EARLY) early.push({ input, at: Date.now() });
    return null;
  }
  if (!allowed(input.type, level)) return null;
  const crumbs = mode === "user" && getConfig().capture.breadcrumbs ? recentBreadcrumbs() : [];
  const ev = buildEvent(input, { route: currentRoute, release: getConfig().release, env: readEnv(), breadcrumbs: crumbs });
  if (collapsed(ev, fingerprint(ev)) || !withinBudget(ev)) return null;
  enqueue(ev);
  return ev;
}

/** Runs a hook body so that nothing it does can reach the app. */
function guard(fn: () => void): void {
  try { fn(); } catch { /* diagnostics must never throw into the page */ }
}

// ---------------------------------------------------------------------------------------------------------------- describing values

/** A short, shallow description of any value: strings as they are, errors by name and message, everything else by type only. Objects are never serialised. */
function describe(value: unknown): string {
  if (typeof value === "string") return value;
  if (value instanceof Error) return `${value.name}: ${value.message}`;
  if (value === null || value === undefined || typeof value === "number" || typeof value === "boolean" || typeof value === "bigint") return String(value);
  if (typeof value === "function") return "[function]";
  if (typeof value === "symbol") return "[symbol]";
  return `[${Object.prototype.toString.call(value).slice(8, -1)}]`;
}

function stackOf(value: unknown): string | null {
  return value instanceof Error && typeof value.stack === "string" ? value.stack : null;
}

function isAbort(value: unknown): boolean {
  return value instanceof DOMException && value.name === "AbortError";
}

// ---------------------------------------------------------------------------------------------------------------- hooks

function onWindowError(e: ErrorEvent): void {
  guard(() => {
    if (!(e instanceof ErrorEvent) || (e.target !== window && e.target !== null)) return;
    const message = e.error instanceof Error ? describe(e.error) : e.message;
    if (!message || NOISE.test(message.trim()) || /^(?:chrome|moz|safari|safari-web)-extension:/i.test(e.filename)) return;
    const stack = stackOf(e.error) ?? (e.filename ? `at ${e.filename}:${e.lineno}:${e.colno}` : null);
    emit({ type: "error", message, stack });
  });
}

function onRejection(e: PromiseRejectionEvent): void {
  guard(() => {
    const reason: unknown = e.reason;
    if (isAbort(reason) || (typeof reason === "object" && reason !== null && captured.has(reason))) return; // a user cancel, or a failed call already reported by api()
    emit({ type: "unhandledrejection", message: describe(reason), stack: stackOf(reason) });
  });
}

function blockedOrigin(uri: string): string {
  try { return new URL(uri).origin; } catch { return uri.slice(0, 40); } // "inline", "eval", "data" and the like
}

function onCsp(e: SecurityPolicyViolationEvent): void {
  guard(() => {
    const directive = e.effectiveDirective || e.violatedDirective;
    emit({ type: "csp", message: `Blocked by ${directive}`, extra: { blocked: blockedOrigin(e.blockedURI), directive } });
  });
}

function onContextLost(e: Event): void {
  guard(() => {
    const target = e.target;
    emit({ type: "webgl", message: "WebGL context lost", extra: { component: target instanceof HTMLElement ? (target.closest<HTMLElement>("[data-diag-component]")?.dataset.diagComponent ?? "canvas") : "canvas" } });
  });
}

function wrapConsole(): () => void {
  const original = { error: console.error, warn: console.warn };
  const wrap = (method: "error" | "warn", level: EventLevel) => {
    const wrapped = function (...args: unknown[]) {
      Reflect.apply(original[method], console, args);
      if (inConsole || mode !== "user") return;
      inConsole = true;
      guard(() => {
        const text = args.map(describe).join(" ");
        addBreadcrumb("console", `${method}: ${text}`);
        emit({ type: "console", level, message: text, stack: stackOf(args.find((a) => a instanceof Error)) });
      });
      inConsole = false;
    };
    console[method] = wrapped;
    return wrapped;
  };
  const wrappedError = wrap("error", "error");
  const wrappedWarn = wrap("warn", "warning");
  return () => {
    if (console.error === wrappedError) console.error = original.error;
    if (console.warn === wrappedWarn) console.warn = original.warn;
  };
}

function observeLongTasks(): () => void {
  if (typeof PerformanceObserver === "undefined" || !PerformanceObserver.supportedEntryTypes?.includes("longtask")) return () => {};
  const observer = new PerformanceObserver((list) => guard(() => {
    const limit = getConfig().capture.longtask_ms;
    for (const entry of list.getEntries()) {
      if (entry.duration < limit || entry.startTime + performance.timeOrigin - lastLongtask < LONGTASK_GAP_MS) continue;
      lastLongtask = entry.startTime + performance.timeOrigin;
      emit({ type: "longtask", message: `Long task of ${Math.round(entry.duration)} ms`, extra: { duration_ms: Math.round(entry.duration) } });
    }
  }));
  observer.observe({ type: "longtask" });
  return () => observer.disconnect();
}

function startUserHooks(): void {
  if (userHooks.length > 0) return;
  userHooks = [wrapConsole(), observeLongTasks(), installDomBreadcrumbs((label) => emit({ type: "action", message: label }))];
  refreshTimer = setInterval(() => { void loadConfig(base); }, CONFIG_REFRESH_MS);
  void loadConfig(base);
}

function stopUserHooks(): void {
  userHooks.forEach((stop) => guard(stop));
  userHooks = [];
  clearInterval(refreshTimer);
  refreshTimer = undefined;
}

/** Applies what the server's configuration says: breadcrumb recording, and nothing kept when the workspace or the user switched capture off. */
function applyConfig(): void {
  const { status, config } = getConfigState();
  setBreadcrumbsRecording(mode === "user" && config.capture.breadcrumbs && config.enabled && !config.opted_out);
  if (!config.enabled || config.opted_out) { dropQueued(); early = []; }
  else if (status === "ready") halted = false;
}

// ---------------------------------------------------------------------------------------------------------------- public surface

/** Installs the always-on hooks once (window error, unhandledrejection, CSP, WebGL context loss, transport listeners). Safe to call again. */
export function startCapture(apiBase: string): void {
  if (started || typeof window === "undefined") return;
  started = true;
  base = apiBase;
  currentRoute = routeTemplate(window.location.pathname);
  startTransport({ base, onHalt: () => { halted = true; dropQueued(); } });
  window.addEventListener("error", onWindowError);
  window.addEventListener("unhandledrejection", onRejection);
  document.addEventListener("securitypolicyviolation", onCsp);
  document.addEventListener("webglcontextlost", onContextLost, true); // the event does not bubble: capture sees every canvas
  removeTransportListeners = installTransportListeners(() => mode === "user");
  unsubscribeConfig = subscribeConfig(applyConfig);
  if (wantedAuth !== null) setAuthenticated(wantedAuth); // the gate may have known the session before the hooks were installed
}

/** Removes the always-on hooks again (the provider unmounted). The session mode and the signed in hooks stay as they are, so a remount carries on. */
export function stopCapture(): void {
  if (!started) return;
  started = false;
  window.removeEventListener("error", onWindowError);
  window.removeEventListener("unhandledrejection", onRejection);
  document.removeEventListener("securitypolicyviolation", onCsp);
  document.removeEventListener("webglcontextlost", onContextLost, true);
  removeTransportListeners?.();
  removeTransportListeners = null;
  unsubscribeConfig?.();
  unsubscribeConfig = null;
}

/** Signed in people are watched as far as the workspace configuration says; signed out visitors only for crashes. Called whenever the session changes. */
export function setAuthenticated(authenticated: boolean): void {
  wantedAuth = authenticated;
  if (!started) return;
  const next: DiagMode = authenticated ? "user" : "anonymous";
  if (next === mode) return;
  const previous = mode;
  mode = next;
  halted = false;
  pollFilter = createPollFilter();
  if (previous === "user") { stopUserHooks(); dropQueued(); stamps.length = 0; }
  if (next === "user") {
    resetConfig();
    setBreadcrumbsRecording(true);
    startUserHooks();
    addBreadcrumb("nav", currentRoute);
    adoptStoredEvents();
  } else {
    setBreadcrumbsRecording(false);
    resetConfig();
  }
  setTransportReady(true);
  const waiting = early;
  early = [];
  for (const item of waiting) emit(item.input);
}

/** A route change: a breadcrumb, and a page view when the workspace collects them. */
export function recordNavigation(pathname: string): void {
  guard(() => {
    currentRoute = routeTemplate(pathname);
    addBreadcrumb("nav", currentRoute);
    emit({ type: "pageview", message: currentRoute });
  });
}

export function recordBreadcrumb(type: BreadcrumbType, message: string): void {
  guard(() => addBreadcrumb(type, message));
}

type ApiCall = {
  method: string;
  path: string;
  /** HTTP status; 0 when the request never got an answer. */
  status: number;
  durationMs: number;
  traceId?: string | null;
  requestId?: string | null;
  /** The error that came out of the call, so a later unhandled rejection of the same error is not counted twice. */
  error?: object;
  timedOut?: boolean;
  /** A 2xx whose body could not be read (an empty, truncated or HTML reply, usually a proxy). */
  unreadable?: boolean;
};

// The browser cancels every request still in flight when a page is left (a reload, a hard navigation, closing the tab) and reports each as "no answer" (status 0). That is not a
// network failure: it made an issue for a person who simply navigated (seen in the logs: the proxy logged the cancelled notifications stream in the same second).
let leavingPage = false;
if (typeof window !== "undefined") {
  window.addEventListener("pagehide", () => { leavingPage = true; }, { capture: true });
  window.addEventListener("pageshow", () => { leavingPage = false; }, { capture: true });
}

/** One finished API call: a breadcrumb always, an event when the configuration says this kind of outcome is worth keeping. */
export function recordApiCall(call: ApiCall): void {
  if (call.status === 0 && leavingPage) return;
  guard(() => {
    const route = apiRouteTemplate(call.path);
    if (route.startsWith("/api/diagnostics")) return; // the diagnostics endpoints never report themselves
    const traceId = call.traceId ?? null;
    if (traceId && TRACE_ID.test(traceId)) {
      lastTrace = { id: traceId, at: Date.now() };
      if (call.status === 0 || call.status >= 400) lastFailedTrace = lastTrace;
    }
    if (pollFilter(call.method, route, call.status, Date.now())) {
      addBreadcrumb("api", `${call.method.toUpperCase()} ${route} ${call.status || "failed"}`, { method: call.method, route, status: call.status, duration_ms: call.durationMs, trace_id: traceId ?? undefined });
    }
    if (call.error) captured.add(call.error);
    const cfg = getConfig().capture;
    const api: ApiInfo = { method: call.method, route, status: call.status, duration_ms: call.durationMs };
    const shared = { traceId, requestId: call.requestId ?? null, api };
    const label = `${call.method.toUpperCase()} ${route}`;
    if (call.unreadable) { if (cfg.api_5xx) emit({ ...shared, type: "api_error", message: `Unreadable reply: ${label}` }); }
    else if (call.status === 0) emit({ ...shared, type: call.timedOut ? "timeout" : "network", message: `${call.timedOut ? "Timed out" : "No answer"}: ${label}` });
    else if (call.status >= 500 && cfg.api_5xx) emit({ ...shared, type: "api_error", message: `HTTP ${call.status}: ${label}` });
    else if (call.status >= 400 && call.status < 500 && cfg.api_4xx && !cfg.api_4xx_ignore.includes(call.status)) emit({ ...shared, type: "api_error", level: "warning", message: `HTTP ${call.status}: ${label}` });
    else if (call.status < 400 && cfg.slow_api && call.durationMs >= cfg.slow_api_ms) emit({ ...shared, type: "slow_api", message: `Slow call: ${label}` });
  });
}

/** A render failure caught by an error boundary (a component name and, for Next's own error pages, the digest). */
export function recordBoundary(error: unknown, component: string, digest?: string): void {
  guard(() => {
    emit({ type: "boundary", message: describe(error), stack: stackOf(error), extra: { component, digest: digest ?? "" } });
  });
}

/**
 * A crash where nothing else is running (the root layout failed, so no provider started capture): starts the hooks, treats the visitor as
 * unauthenticated when the session is not known yet, and sends the event at once with the browser's keepalive.
 */
export function recordCrash(apiBase: string, error: unknown, component: string, digest?: string): void {
  guard(() => {
    startCapture(apiBase);
    if (mode === "pending") setAuthenticated(false);
    recordBoundary(error, component, digest);
    flushOnHide(false);
  });
}

/** The most recent trace id the API sent: a failed call's within the last five minutes, else the latest of any call. */
export function recentTraceId(): string | null {
  const failed = lastFailedTrace && Date.now() - lastFailedTrace.at < 5 * 60_000 ? lastFailedTrace : null;
  return (failed ?? lastTrace)?.id ?? null;
}

export function recentSteps(): Breadcrumb[] {
  return recentBreadcrumbs().slice(-50);
}

/** Re-reads the configuration now (after the person changed their preferences). */
export function refreshConfig(): Promise<void> {
  return loadConfig(base);
}
