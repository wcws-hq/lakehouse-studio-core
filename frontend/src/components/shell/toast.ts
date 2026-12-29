// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { useSyncExternalStore } from "react";
import { diag } from "@/lib/diagnostics";

/**
 * The one place the app tells the user what just happened: `toast.success("Saved")`, `toast.error(err)`, `toast.promise(...)`.
 * The store lives outside React so any code (event handlers, the `api()` helper, the live notification stream) can raise a toast.
 * `<Toaster />` (mounted once in the root layout) renders it. Timing rules live here; the Toaster only draws the state.
 */

export type ToastSeverity = "success" | "info" | "warning" | "error" | "loading";
export type ToastPosition = "bottom-right" | "bottom-left" | "bottom-center" | "top-right" | "top-left" | "top-center";
export type ToastDuration = "short" | "normal" | "long" | "sticky";

export interface ToastAction {
  label: string;
  /** Runs when the button is pressed; the toast closes afterwards unless it returns `false`. */
  onClick?: () => void | false;
  /** App-relative link opened with the router (a "View run" or "Open" button). */
  href?: string;
}

export interface ToastOptions {
  /** Explicit identity: raising a toast with the id of a visible one updates it in place (loading, then done). */
  id?: string;
  /** Dedupe key. A visible toast with the same key is refreshed and counts up instead of stacking. Defaults to severity + message. */
  key?: string;
  description?: string;
  /** Milliseconds before it closes by itself. `Infinity` keeps it until dismissed. */
  duration?: number;
  action?: ToastAction;
  /** Called once when the toast goes away, whether the user closed it, it timed out or `toast.dismiss` removed it. */
  onClose?: () => void;
  /** Server notification event behind this toast (job.failed ...); used for per-event preferences. */
  event?: string;
  /** Called when the toast body or its action is pressed. */
  onOpen?: () => void;
  /** Skip the system notification that is normally raised while the tab is hidden. */
  native?: boolean;
}

export interface ToastItem {
  id: string;
  key: string;
  severity: ToastSeverity;
  message: string;
  description?: string;
  action?: ToastAction;
  /** Total lifetime of the current run of the timer; Infinity when the toast stays. */
  duration: number;
  /** How many times the same key was raised while visible. */
  count: number;
  /** Bumps on every refresh so the progress bar restarts. */
  revision: number;
  event?: string;
  onOpen?: () => void;
}

export interface ToastPrefs {
  position: ToastPosition;
  duration: ToastDuration;
  /** Errors stay until dismissed. When off they follow `duration` like warnings. */
  stickyErrors: boolean;
  muted: boolean;
  severities: Record<"success" | "info" | "warning" | "error", boolean>;
  /** Server events that are not shown as toasts (they still reach the bell and every other channel). */
  mutedEvents: string[];
}

export const DEFAULT_TOAST_PREFS: ToastPrefs = {
  position: "bottom-right",
  duration: "normal",
  stickyErrors: true,
  muted: false,
  severities: { success: true, info: true, warning: true, error: true },
  mutedEvents: [],
};

export const MAX_VISIBLE = 4;
const MAX_TOTAL = 12;
const BASE_MS: Record<"success" | "info" | "warning", number> = { success: 4000, info: 5000, warning: 8000 };
const SCALE: Record<Exclude<ToastDuration, "sticky">, number> = { short: 0.6, normal: 1, long: 2 };
const ERROR_MS = 12_000;
const PREFS_KEY = "ls-toast-prefs";

interface Runtime { timer: number | null; startedAt: number; remaining: number }

let items: ToastItem[] = [];
let prefs: ToastPrefs = DEFAULT_TOAST_PREFS;
let paused = false;
let nextId = 1;
const runtime = new Map<string, Runtime>();
const closers = new Map<string, () => void>();
const holds = new Set<string>();
const listeners = new Set<() => void>();
const prefListeners = new Set<() => void>();

const emit = () => listeners.forEach((l) => l());

function readStoredPrefs(): ToastPrefs {
  if (typeof window === "undefined") return DEFAULT_TOAST_PREFS;
  try {
    const raw = window.localStorage.getItem(PREFS_KEY);
    return raw ? normalizePrefs(JSON.parse(raw)) : DEFAULT_TOAST_PREFS;
  } catch {
    return DEFAULT_TOAST_PREFS;
  }
}

const POSITIONS: ToastPosition[] = ["bottom-right", "bottom-left", "bottom-center", "top-right", "top-left", "top-center"];
const DURATIONS: ToastDuration[] = ["short", "normal", "long", "sticky"];

/** Fills gaps and drops junk so a stored or server-sent value can never break the Toaster. */
export function normalizePrefs(raw: unknown): ToastPrefs {
  const r = (raw && typeof raw === "object" ? raw : {}) as Partial<ToastPrefs>;
  const sev = (r.severities && typeof r.severities === "object" ? r.severities : {}) as Partial<ToastPrefs["severities"]>;
  return {
    position: POSITIONS.includes(r.position as ToastPosition) ? (r.position as ToastPosition) : DEFAULT_TOAST_PREFS.position,
    duration: DURATIONS.includes(r.duration as ToastDuration) ? (r.duration as ToastDuration) : DEFAULT_TOAST_PREFS.duration,
    stickyErrors: typeof r.stickyErrors === "boolean" ? r.stickyErrors : DEFAULT_TOAST_PREFS.stickyErrors,
    muted: r.muted === true,
    severities: {
      success: sev.success !== false, info: sev.info !== false, warning: sev.warning !== false, error: sev.error !== false,
    },
    mutedEvents: Array.isArray(r.mutedEvents) ? r.mutedEvents.filter((e): e is string => typeof e === "string") : [],
  };
}

function lifetime(severity: ToastSeverity, explicit?: number): number {
  if (explicit !== undefined) return explicit;
  if (severity === "loading") return Infinity;
  if (severity === "error") return prefs.stickyErrors || prefs.duration === "sticky" ? Infinity : ERROR_MS * SCALE[prefs.duration];
  if (prefs.duration === "sticky") return Infinity;
  return BASE_MS[severity] * SCALE[prefs.duration];
}

function stop(id: string) {
  const rt = runtime.get(id);
  if (rt?.timer) clearTimeout(rt.timer);
}

function arm(id: string, ms: number) {
  stop(id);
  if (!Number.isFinite(ms)) { runtime.set(id, { timer: null, startedAt: 0, remaining: Infinity }); return; }
  if (holds.size > 0) { runtime.set(id, { timer: null, startedAt: 0, remaining: ms }); return; }
  runtime.set(id, { timer: window.setTimeout(() => dismiss(id), ms), startedAt: Date.now(), remaining: ms });
}

function setHold(reason: string, on: boolean) {
  const before = holds.size;
  if (on) holds.add(reason); else holds.delete(reason);
  if (before === 0 && holds.size > 0) {
    for (const [id, rt] of runtime) {
      if (rt.timer) { clearTimeout(rt.timer); runtime.set(id, { timer: null, startedAt: 0, remaining: Math.max(0, rt.remaining - (Date.now() - rt.startedAt)) }); }
    }
  } else if (before > 0 && holds.size === 0) {
    for (const [id, rt] of runtime) if (Number.isFinite(rt.remaining)) arm(id, Math.max(rt.remaining, 1200));
  }
  paused = holds.size > 0;
  emit();
}

function suppressed(severity: ToastSeverity, event?: string): boolean {
  if (prefs.muted) return true;
  if (event && prefs.mutedEvents.includes(event)) return true;
  return severity !== "loading" && !prefs.severities[severity];
}

/** True for an error the `api()` helper has already shown as a toast. */
export function isReported(value: unknown): boolean {
  return typeof value === "object" && value !== null && "reported" in value && value.reported === true;
}

function message(value: unknown): string {
  if (typeof value === "string") return value;
  if (value instanceof Error) return value.message;
  return String(value);
}

function push(severity: ToastSeverity, value: unknown, opts: ToastOptions = {}): string {
  if (severity === "error" && isReported(value)) return "";
  const text = message(value).trim() || "Something went wrong";
  const id = opts.id ?? `t${nextId++}`;
  if (suppressed(severity, opts.event)) { if (opts.id) dismiss(opts.id); return id; }
  if (severity !== "loading") diag.breadcrumb("toast", `${severity}: ${text}`);
  const key = opts.key ?? opts.id ?? `${severity}:${text}`;
  const duration = lifetime(severity, opts.duration);
  const existing = items.find((t) => t.id === opts.id) ?? items.find((t) => t.key === key);
  if (opts.onClose) closers.set(existing?.id ?? id, opts.onClose);
  if (existing) {
    const fresh = existing.severity === severity && existing.message === text;
    items = items.map((t) => (t === existing ? {
      ...t, severity, message: text, description: opts.description, action: opts.action, duration, event: opts.event, onOpen: opts.onOpen,
      count: fresh && opts.id === undefined ? t.count + 1 : 1, revision: t.revision + 1,
    } : t));
    arm(existing.id, duration);
  } else {
    items = [...items, { id, key, severity, message: text, description: opts.description, action: opts.action, duration, count: 1, revision: 0, event: opts.event, onOpen: opts.onOpen }];
    arm(id, duration);
    while (items.length > MAX_TOTAL) dismiss(items.find((t) => t.severity !== "error" && t.severity !== "loading")?.id ?? items[0].id);
    if (severity !== "loading" && opts.native !== false) nativeNotify(text, opts);
  }
  emit();
  return existing?.id ?? id;
}

/** Closes one toast, or all of them without an id. */
function dismiss(id?: string): void {
  const gone = id === undefined ? items : items.filter((t) => t.id === id);
  if (gone.length === 0) return;
  items = id === undefined ? [] : items.filter((t) => t.id !== id);
  if (items.length === 0) { holds.delete("pointer"); holds.delete("focus"); paused = holds.size > 0; } // the hovered card is gone, so no leave event will come
  for (const t of gone) {
    stop(t.id);
    runtime.delete(t.id);
    const close = closers.get(t.id);
    closers.delete(t.id);
    close?.();
  }
  emit();
}

type Resolvable<T> = string | ((value: T) => string);

export interface PromiseMessages<T> {
  loading: string;
  success: Resolvable<T>;
  /** Defaults to the error message. Return an empty string to close the loading toast without an error toast. */
  error?: Resolvable<unknown>;
}

export const toast = {
  success: (value: unknown, opts?: ToastOptions) => push("success", value, opts),
  info: (value: unknown, opts?: ToastOptions) => push("info", value, opts),
  warning: (value: unknown, opts?: ToastOptions) => push("warning", value, opts),
  /** Accepts an Error or a string. An `ApiError` that the `api()` helper already showed is not shown twice. */
  error: (value: unknown, opts?: ToastOptions) => push("error", value, opts),
  loading: (value: string, opts?: ToastOptions) => push("loading", value, opts),
  dismiss,
  /** A loading toast that turns into a success or error toast when the promise settles. Resolves with the promise's own result. */
  async promise<T>(p: Promise<T>, msg: PromiseMessages<T>, opts?: ToastOptions): Promise<T> {
    const id = push("loading", msg.loading, { ...opts, id: opts?.id ?? `p${nextId++}` });
    try {
      const value = await p;
      push("success", typeof msg.success === "function" ? msg.success(value) : msg.success, { ...opts, id });
      return value;
    } catch (e) {
      const text = typeof msg.error === "function" ? msg.error(e) : msg.error ?? message(e);
      if (!text || isReported(e)) dismiss(id); else push("error", text, { ...opts, id });
      throw e;
    }
  },
};

// ------------------------------------------------------------------ preferences

export function getToastPrefs(): ToastPrefs { return prefs; }

export function setToastPrefs(next: ToastPrefs): void {
  prefs = normalizePrefs(next);
  try { window.localStorage.setItem(PREFS_KEY, JSON.stringify(prefs)); } catch { /* private mode: the server copy still applies */ }
  if (prefs.muted) dismiss();
  prefListeners.forEach((l) => l());
}

/** Loads the cached preferences once the app is running in the browser (the server render always starts from the defaults). */
export function loadStoredToastPrefs(): void {
  const stored = readStoredPrefs();
  if (JSON.stringify(stored) !== JSON.stringify(prefs)) { prefs = stored; prefListeners.forEach((l) => l()); }
}

// ------------------------------------------------------------------ system notifications while the tab is hidden

const BROWSER_KEY = "ls-browser-notifications";

/** The user's own switch for system notifications from this browser (the permission itself is the browser's). */
export const browserNotifications = {
  enabled: () => {
    if (typeof window === "undefined") return false;
    try { return window.localStorage.getItem(BROWSER_KEY) === "1"; } catch { return false; }
  },
  set: (on: boolean) => {
    try { window.localStorage.setItem(BROWSER_KEY, on ? "1" : "0"); } catch { /* storage unavailable: the switch stays off */ }
    window.dispatchEvent(new Event(BROWSER_KEY));
  },
  event: BROWSER_KEY,
};

export function nativeAvailable(): boolean {
  return typeof window !== "undefined" && "Notification" in window && window.isSecureContext;
}

function nativeNotify(title: string, opts: ToastOptions): void {
  if (typeof document === "undefined" || !document.hidden || !nativeAvailable()) return;
  if (Notification.permission !== "granted" || !browserNotifications.enabled()) return;
  showNative(title, opts.description ?? "", opts.event, opts.action?.href, opts.onOpen);
}

/** One system notification. Same tag as the Web Push worker uses (the event name), so a push for the same event replaces it. */
export function showNative(title: string, body: string, tag: string | undefined, href: string | undefined, onOpen?: () => void): Notification | null {
  if (!nativeAvailable() || Notification.permission !== "granted") return null;
  const n = new Notification(title, { body, tag, icon: "/favicon.ico" });
  n.onclick = () => {
    window.focus();
    n.close();
    onOpen?.();
    if (href) window.dispatchEvent(new CustomEvent(NAVIGATE_EVENT, { detail: href }));
  };
  return n;
}

/** The Toaster routes this to the Next router so native notification clicks can deep link without a page reload. */
export const NAVIGATE_EVENT = "ls:toast-navigate";

// ------------------------------------------------------------------ React bindings

const subscribe = (l: () => void) => { listeners.add(l); return () => { listeners.delete(l); }; };
const subscribePrefs = (l: () => void) => { prefListeners.add(l); return () => { prefListeners.delete(l); }; };

export function useToasts(): ToastItem[] { return useSyncExternalStore(subscribe, () => items, () => items); }
/** True while a hover, keyboard focus or a hidden tab holds the timers. */
export function useToastsPaused(): boolean { return useSyncExternalStore(subscribe, () => paused, () => false); }
export function useToastPrefs(): ToastPrefs { return useSyncExternalStore(subscribePrefs, () => prefs, () => DEFAULT_TOAST_PREFS); }


/** Toaster plumbing: pause every timer while the pointer or focus is inside the stack, or the tab is hidden. */
export const toastHold = setHold;

/** The toast functions for components that prefer a hook (`const toast = useToast()`); same object as the module export. */
export function useToast() { return toast; }

/** Copies text and tells the user: "Path copied" or the reason it failed. `what` is the noun: "Path", "Link", "SQL". */
export async function copyText(text: string, what = "Text"): Promise<boolean> {
  try {
    await navigator.clipboard.writeText(text);
    toast.success(`${what} copied`, { key: `copied:${what}` });
    return true;
  } catch {
    toast.error("The browser blocked clipboard access. Copy it by hand instead.", { key: "copy-blocked" });
    return false;
  }
}
