// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { DIAG_QUEUE_KEY } from "@/components/auth/userStorage";
import { getConfig } from "./config";
import { tabSessionId } from "./env";
import type { DiagEvent, IngestResponse } from "./types";

/**
 * Delivery of events to POST /api/diagnostics/client-events. Rules that keep it harmless:
 *  - it uses its own `fetch` and never the `api()` helper, so a failing diagnostics endpoint is never reported as an error (no recursion);
 *  - nothing here awaits on the UI path, throws, or logs to the console;
 *  - failures back off exponentially with jitter (5 s doubling to 5 min), a 429 or `rate_limited` waits for the server's `retry_after`,
 *    and after 8 failures in a row it stops sending until the next page load (a 202 from a request still in flight resets it);
 *  - a 202 with reason `disabled` or `opted_out` stops capture for the session;
 *  - unsent events wait in localStorage (`ls-diag-queue`, at most 200 events and 100 KB, oldest dropped first); the server accepts an event id once,
 *    so re-sending after a page change is safe.
 */

const SEND_TIMEOUT_MS = 15_000;
const BACKOFF_BASE_MS = 5000;
const BACKOFF_CAP_MS = 300_000;
const HARD_STOP_AFTER = 8;
const MAX_QUEUE = 200;
const MAX_STORED_BYTES = 100_000;
const MAX_RETRY_AFTER_S = 300;

type HaltReason = "disabled" | "opted_out";
type Hooks = { base: string; onHalt: (reason: HaltReason) => void };

let hooks: Hooks | null = null;
let queue: DiagEvent[] = [];
let sending: DiagEvent[] | null = null;
let timer: ReturnType<typeof setTimeout> | null = null;
let ready = false;
let failures = 0;
let pausedUntil = 0;
let stopped = false;

const encoder = typeof TextEncoder === "undefined" ? null : new TextEncoder();
const bytesOf = (text: string): number => (encoder ? encoder.encode(text).length : text.length);

export function startTransport(next: Hooks): void {
  hooks = next;
}

/** Sending is held back until the session is known (the first answer of the auth status). */
export function setTransportReady(on: boolean): void {
  ready = on;
  if (on) schedule(0);
}

/** True while the event still waits in the queue (so a repeat can raise its count before it is sent). */
export function isPending(event: DiagEvent): boolean { return queue.includes(event); }

// ---------------------------------------------------------------------------------------------------------------- offline queue

function readStored(): DiagEvent[] {
  try {
    const parsed: unknown = JSON.parse(localStorage.getItem(DIAG_QUEUE_KEY) ?? "[]");
    if (!Array.isArray(parsed)) return [];
    return parsed.filter((e): e is DiagEvent => typeof e === "object" && e !== null && typeof (e as DiagEvent).id === "string" && typeof (e as DiagEvent).type === "string").slice(-MAX_QUEUE);
  } catch {
    return [];
  }
}

function store(events: DiagEvent[]): void {
  try {
    let keep = events.slice(-MAX_QUEUE);
    let json = JSON.stringify(keep);
    while (keep.length > 0 && bytesOf(json) > MAX_STORED_BYTES) {
      keep = keep.slice(Math.ceil(keep.length / 4)); // drop the oldest quarter, then measure again
      json = JSON.stringify(keep);
    }
    if (keep.length === 0) localStorage.removeItem(DIAG_QUEUE_KEY);
    else localStorage.setItem(DIAG_QUEUE_KEY, json);
  } catch { /* storage full or unavailable: the events stay in memory only */ }
}

function forget(): void {
  try { localStorage.removeItem(DIAG_QUEUE_KEY); } catch { /* nothing stored */ }
}

/** Picks up what an earlier page of this signed-in user could not deliver. */
export function adoptStoredEvents(): void {
  const seen = new Set([...queue, ...(sending ?? [])].map((e) => e.id));
  const stored = readStored().filter((e) => !seen.has(e.id));
  if (stored.length === 0) return;
  queue = [...stored, ...queue].slice(-MAX_QUEUE);
  schedule();
}

/** Forgets everything not yet sent, in memory and in storage (opt-out, sign-out, a halted session). */
export function dropQueued(): void {
  queue = [];
  forget();
}

// ---------------------------------------------------------------------------------------------------------------- batching

export function enqueue(event: DiagEvent): void {
  queue.push(event);
  if (queue.length > MAX_QUEUE) queue.splice(0, queue.length - MAX_QUEUE); // drop oldest
  schedule();
}

function schedule(delay?: number): void {
  if (timer || !ready || stopped || queue.length === 0) return;
  const wait = delay ?? Math.max(getConfig().limits.batch_interval_ms, pausedUntil - Date.now());
  timer = setTimeout(() => { timer = null; void flush(); }, wait);
}

/** The next batch: as many queued events as fit the count and byte limits (an event that cannot fit alone is shrunk, then dropped). */
function takeBatch(): DiagEvent[] {
  const { max_events_per_batch: maxCount, max_batch_bytes: maxBytes } = getConfig().limits;
  const batch: DiagEvent[] = [];
  let size = 200; // the envelope
  while (queue.length > 0 && batch.length < maxCount) {
    let next = queue[0];
    let cost = bytesOf(JSON.stringify(next)) + 1;
    if (cost > maxBytes - 200) {
      next = { ...next, breadcrumbs: [] };
      cost = bytesOf(JSON.stringify(next)) + 1;
      if (cost > maxBytes - 200) { queue.shift(); continue; }
    }
    if (size + cost > maxBytes) break;
    queue.shift();
    batch.push(next);
    size += cost;
  }
  return batch;
}

function backoff(): void {
  failures++;
  if (failures >= HARD_STOP_AFTER) { stopped = true; return; }
  const delay = Math.min(BACKOFF_CAP_MS, BACKOFF_BASE_MS * 2 ** (failures - 1));
  pausedUntil = Date.now() + Math.round(delay * (0.5 + Math.random() * 0.5));
}

function pauseFor(seconds: number | null | undefined, fallbackMs: number): void {
  const ms = typeof seconds === "number" && seconds > 0 ? Math.min(seconds, MAX_RETRY_AFTER_S) * 1000 : fallbackMs;
  pausedUntil = Date.now() + ms;
}

async function answer(res: Response, batch: DiagEvent[]): Promise<void> {
  if (res.status === 202 || res.ok) {
    failures = 0;
    stopped = false;
    const body: Partial<IngestResponse> | null = await res.json().catch(() => null);
    if (body?.reason === "disabled" || body?.reason === "opted_out") { hooks?.onHalt(body.reason); return; }
    if (body?.reason === "rate_limited") pauseFor(body.retry_after, 60_000);
    return;
  }
  if (res.status === 429) {
    const header = Number(res.headers.get("retry-after"));
    const body: { retry_after?: number } | null = await res.json().catch(() => null);
    queue = [...batch, ...queue].slice(-MAX_QUEUE);
    pauseFor(Number.isFinite(header) && header > 0 ? header : body?.retry_after, 60_000);
    return;
  }
  if (res.status >= 400 && res.status < 500 && res.status !== 408) { backoff(); return; } // the server refused this batch for good: sending it again cannot help
  queue = [...batch, ...queue].slice(-MAX_QUEUE);
  backoff();
}

/** Sends the next batch. Never throws; the caller never waits for it. */
async function flush(): Promise<void> {
  if (!hooks || !ready || sending || stopped || queue.length === 0) return;
  if (Date.now() < pausedUntil) { schedule(); return; }
  if (typeof navigator !== "undefined" && navigator.onLine === false) { store(queue); return; } // `online` flushes again
  const batch = takeBatch();
  if (batch.length === 0) return;
  sending = batch;
  const ctl = new AbortController();
  const abort = setTimeout(() => ctl.abort(), SEND_TIMEOUT_MS);
  try {
    const res = await fetch(`${hooks.base}/api/diagnostics/client-events`, {
      method: "POST", credentials: "include", signal: ctl.signal, headers: { "content-type": "application/json" },
      body: JSON.stringify({ session_id: tabSessionId(), events: batch }),
    });
    await answer(res, batch);
  } catch {
    queue = [...batch, ...queue].slice(-MAX_QUEUE);
    backoff();
    store(queue);
  } finally {
    clearTimeout(abort);
    sending = null;
    if (queue.length === 0) forget();
    schedule(failures === 0 && Date.now() >= pausedUntil ? 250 : undefined); // more waiting: continue soon, or after the pause
  }
}

/**
 * The page is going away or hidden: keep what is unsent in storage (the next page load re-sends it; ids make that safe) and hand the rest to
 * the browser with `keepalive` (or a beacon where `fetch` cannot), which survives the page.
 */
export function flushOnHide(persist: boolean): void {
  try {
    if (!hooks || !ready || queue.length === 0) return;
    if (persist) store([...(sending ?? []), ...queue]);
    if (stopped || Date.now() < pausedUntil || navigator.onLine === false) return;
    const batch = takeBatch();
    if (batch.length === 0) return;
    const body = JSON.stringify({ session_id: tabSessionId(), events: batch });
    const url = `${hooks.base}/api/diagnostics/client-events`;
    void fetch(url, { method: "POST", credentials: "include", keepalive: true, headers: { "content-type": "application/json" }, body })
      .then(async (res) => {
        await answer(res, batch);
        if (queue.length === 0 && !sending) forget(); // delivered while the page lived on: nothing is left for the next load to re-send
      })
      .catch(() => {
        if (typeof navigator.sendBeacon !== "function" || !navigator.sendBeacon(url, new Blob([body], { type: "application/json" }))) queue = [...batch, ...queue].slice(-MAX_QUEUE);
      });
  } catch { /* the page is closing: nothing more can be done */ }
}

/** Flush on hide, on page hide, and when the network returns. Returns the function that removes the listeners. */
export function installTransportListeners(persistOnHide: () => boolean): () => void {
  const hide = () => flushOnHide(persistOnHide());
  const onVisibility = () => { if (document.visibilityState === "hidden") hide(); };
  const online = () => { void flush(); };
  document.addEventListener("visibilitychange", onVisibility);
  window.addEventListener("pagehide", hide);
  window.addEventListener("online", online);
  return () => {
    document.removeEventListener("visibilitychange", onVisibility);
    window.removeEventListener("pagehide", hide);
    window.removeEventListener("online", online);
  };
}
