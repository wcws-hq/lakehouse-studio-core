// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import { API, api, responseError } from "@/app/lib";
import { useFetch } from "@/components/admin/ui";
import { toast } from "@/components/shell";
import { usePolling, type Polled } from "@/components/ops/dashboard/usePolling";
import type {
  BulkAction, EraseResult, ForwarderTest, Issue, IssueComment, IssuePatch, PurgeResult, Report, ReportStatus, Settings, UxTrailUser,
} from "./types";

const BASE = "/api/diagnostics";
/** Longest a single write may take before the page gives up on it and lets the person try again. */
const WRITE_TIMEOUT_MS = 30_000;

export const DIAG_HREF = "/ops/diagnostics";
export const PAGE_SIZE = 50;

/** A query string from the parameters that hold a value; empty, null and undefined ones are left out. */
export function qs(params: Record<string, string | number | boolean | null | undefined>): string {
  const q = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) if (v !== undefined && v !== null && v !== "") q.set(k, String(v));
  const s = q.toString();
  return s ? `?${s}` : "";
}

/** A diagnostics read. `path` is relative to /api/diagnostics; null keeps it idle. `intervalMs` re-reads while the tab is visible. The previous answer stays on screen while the next one loads. */
export function useDx<T>(path: string | null, intervalMs = 0): Polled<T> {
  return usePolling<T>(path === null ? null : `${BASE}${path}`, intervalMs);
}

/** An SSE URL for the live tail. */
export function liveUrl(after: number | null): string {
  return `${API}${BASE}/live${qs({ after })}`;
}

/** The ISO time `ms` milliseconds before now. Call it from event handlers, never while rendering. */
export function isoAgo(ms: number): string {
  return new Date(Date.now() - ms).toISOString();
}

export const traceHref = (id: string) => `${DIAG_HREF}${qs({ tab: "trace", id })}`;
export const issueHref = (id: number, occurrence?: number | null) => `${DIAG_HREF}/issues/${id}${qs({ occurrence })}`;
export const userHref = (id: string) => `${DIAG_HREF}/users/${encodeURIComponent(id)}`;

/** An X-Trace-Id (32 hex) or an X-Request-Id (8 to 64 of letters, digits, dot, underscore, dash). */
export const TRACE_ID_SHAPE = /^[A-Za-z0-9._-]{8,64}$/;

/** A random key for one submit attempt: a retry of the same attempt reuses it so the server stores the write once. */
export function newClientId(): string {
  return crypto.randomUUID().replace(/-/g, "").slice(0, 32);
}

/** A value that follows `value` after it has stayed the same for `ms`; keeps a search box from firing a read per key. */
export function useDebounced<T>(value: T, ms = 350): T {
  const [out, setOut] = useState(value);
  useEffect(() => {
    const t = window.setTimeout(() => setOut(value), ms);
    return () => window.clearTimeout(t);
  }, [value, ms]);
  return out;
}

/**
 * Runs one write at a time: a second press while the first is on its way is ignored, so a button never double-submits.
 * A failure the `api()` helper has not already toasted is toasted here; the result is undefined on failure.
 */
export function useBusy() {
  const [busy, setBusy] = useState(false);
  const lock = useRef(false);
  const run = useCallback(async <T,>(fn: () => Promise<T>): Promise<T | undefined> => {
    if (lock.current) return undefined;
    lock.current = true;
    setBusy(true);
    try {
      return await fn();
    } catch (e) {
      toast.error(e);
      return undefined;
    } finally {
      lock.current = false;
      setBusy(false);
    }
  }, []);
  return { busy, run };
}

export type DiagAccess = { loading: boolean; error: string | null; read: boolean; users: boolean; manage: boolean };

/** The caller's diagnostics permissions from whoami: R, U and M of the contract. */
export function useDiagAccess(): DiagAccess {
  const me = useFetch<{ permissions?: string[] }>("/api/settings/whoami");
  const has = (p: string) => me.data?.permissions?.includes(p) === true;
  return { loading: !me.data && !me.error, error: me.error, read: has("diagnostics.read"), users: has("diagnostics.users.read"), manage: has("diagnostics.manage") };
}

export const MANAGE_HINT = "You need the diagnostics.manage permission to change this.";

/** `field.path: message` pieces of a 422 (the `api()` helper joins the server's violations with "; ") split into per-field messages and the rest. */
export function parseFieldErrors(message: string): { fields: Record<string, string>; general: string[] } {
  const fields: Record<string, string> = {};
  const general: string[] = [];
  for (const piece of message.split("; ")) {
    const m = /^([a-z0-9_]+(?:\.[a-z0-9_]+|\.\d+)*): (.+)$/i.exec(piece);
    if (m) fields[m[1]] = m[2]; else if (piece.trim()) general.push(piece.trim());
  }
  return { fields, general };
}

const json = (body: unknown) => JSON.stringify(body);
const timeout = () => AbortSignal.timeout(WRITE_TIMEOUT_MS);

/** The writes of the diagnostics admin screens. Every one is idempotent on the server, so a retry after a failure is safe. */
export const dx = {
  patchIssue: (id: number, body: IssuePatch) => api<Issue>(`${BASE}/issues/${id}`, { method: "PATCH", body: json(body), signal: timeout() }),
  bulk: (ids: number[], action: BulkAction) => api<{ updated: number }>(`${BASE}/issues/bulk`, { method: "POST", body: json({ ids, action }), signal: timeout() }),
  deleteIssue: (id: number) => api<void>(`${BASE}/issues/${id}`, { method: "DELETE", signal: timeout() }),
  comment: (id: number, text: string, clientId: string) => api<IssueComment>(`${BASE}/issues/${id}/comments`, { method: "POST", body: json({ text, client_id: clientId }), signal: timeout() }),
  fixer: (id: number, occurrence: number | null) => api<{ markdown: string }>(`${BASE}/issues/${id}/fixer${qs({ occurrence })}`, { signal: timeout() }),
  patchReport: (id: number, status: ReportStatus) => api<Report>(`${BASE}/reports/${id}`, { method: "PATCH", body: json({ status }), signal: timeout() }),
  /** Saves settings quietly: the form shows the server's 422 messages next to the fields. */
  putSettings: (body: unknown) => api<Settings>(`${BASE}/settings`, { method: "PUT", body: json(body), quiet: true, signal: timeout() }),
  putUxTrail: (userId: string, days: number) => api<{ users: UxTrailUser[] }>(`${BASE}/ux-trail/${encodeURIComponent(userId)}`, { method: "PUT", body: json({ days }), signal: timeout() }),
  deleteUxTrail: (userId: string) => api<{ users: UxTrailUser[] }>(`${BASE}/ux-trail/${encodeURIComponent(userId)}`, { method: "DELETE", signal: timeout() }),
  purge: () => api<PurgeResult>(`${BASE}/purge`, { method: "POST", signal: timeout() }),
  testAlert: () => api<{ sent: boolean }>(`${BASE}/alerts/test`, { method: "POST", signal: timeout() }),
  testForwarder: () => api<ForwarderTest>(`${BASE}/forwarder/test`, { method: "POST", signal: timeout() }),
  eraseUser: (userId: string) => api<EraseResult>(`${BASE}/users/${encodeURIComponent(userId)}`, { method: "DELETE", signal: timeout() }),

  /** Saves the person's diagnostics data (NDJSON, one `{table,row}` per line) through a browser download; the session cookie authenticates it. */
  async exportUser(userId: string, username: string): Promise<void> {
    const res = await fetch(`${API}${BASE}/users/${encodeURIComponent(userId)}/export`, { credentials: "include", signal: timeout() });
    if (!res.ok) throw await responseError(res);
    const url = URL.createObjectURL(await res.blob());
    const a = document.createElement("a");
    a.href = url;
    a.download = `diagnostics-${username.replace(/[^A-Za-z0-9._-]/g, "_")}.ndjson`;
    a.click();
    URL.revokeObjectURL(url);
    if (res.headers.get("x-export-truncated") === "1") toast.warning("The export was cut at 50000 rows. Narrow it by erasing or exporting per period if you need the rest.");
  },
};
