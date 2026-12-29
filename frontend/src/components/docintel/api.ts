// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { API, ApiError, api, responseError } from "@/app/lib";
import { useFetch } from "@/components/jobs/ui";
import type { ConfigKind, DocumentRecord, Page, ProjectRecord, RunRecord } from "./types";

export { api, useFetch };

/** URL segment of each configuration kind in `/api/docintel/<segment>`. */
export const KIND_SEGMENT: Record<ConfigKind, string> = { schema: "schemas", taxonomy: "taxonomies", policy: "policies" };
export const KIND_LABEL: Record<ConfigKind, string> = { schema: "Schema", taxonomy: "Taxonomy", policy: "Decision policy" };

/** JSON in, JSON out. Failures are toasted by `api` unless `quiet` (a form or pane that shows the error itself). Write the path as a literal so scripts/smoke.py can wire it. */
export function send<T>(method: "POST" | "PUT" | "DELETE" | "PATCH", path: string, body?: unknown, quiet?: boolean): Promise<T> {
  return api<T>(path, { method, body: body === undefined ? undefined : JSON.stringify(body), quiet });
}

/** Multipart upload of one file to `POST /api/docintel/documents`. `signal` cancels it. */
export async function uploadDocument(projectId: string, file: File, opts: { metadata?: Record<string, unknown>; labels?: string[]; signal?: AbortSignal } = {}): Promise<DocumentRecord> {
  const form = new FormData();
  form.set("project_id", projectId);
  form.set("file", file, file.name);
  if (opts.metadata) form.set("metadata", JSON.stringify(opts.metadata));
  if (opts.labels?.length) form.set("labels", JSON.stringify(opts.labels));
  let res: Response;
  try {
    res = await fetch(`${API}/api/docintel/documents`, { method: "POST", body: form, signal: opts.signal });
  } catch (e) {
    if (e instanceof DOMException && e.name === "AbortError") throw e;
    throw new ApiError("Could not reach the Lakehouse Studio API. Check that it is running.", 0);
  }
  if (!res.ok) throw await responseError(res);
  return res.json();
}

/** Absolute URL of a rendered page image (`<img src>` and canvas drawing). `thumb` asks for the small version. */
export function pageImageUrl(documentId: string, page: number, thumb = false): string {
  return `${API}/api/docintel/documents/${documentId}/pages/${page}/image${thumb ? "?thumb=true" : ""}`;
}

/** Absolute URL of the original file (download link). */
export function originalUrl(documentId: string): string {
  return `${API}/api/docintel/documents/${documentId}/original`;
}

/** Fetches a text or binary endpoint of the API (markdown, CSV, plain text) with the same base and credentials as `api()`. */
export async function fetchText(path: string): Promise<string> {
  const res = await fetch(`${API}${path}`);
  if (!res.ok) throw await responseError(res);
  return res.text();
}

const TERMINAL_RUN: RunRecord["status"][] = ["succeeded", "failed", "cancelled", "needs_review"];

/**
 * Follows one run: server-sent events while it runs (`progress`, then `done` with the full record), and a plain fetch when it already finished.
 * `null` runId idles. The hook returns the latest record, and `error` when the run or the stream cannot be read.
 */
export function useRun(runId: string | null): { run: RunRecord | null; error: string | null } {
  const [run, setRun] = useState<RunRecord | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    if (!runId) return;
    let alive = true;
    let source: EventSource | null = null;
    const finish = (r: RunRecord) => { if (alive) { setRun(r); setError(null); } };
    const fetchOnce = () => api<RunRecord>(`/api/docintel/runs/${runId}`, { quiet: true }).then(finish).catch((e: Error) => { if (alive) setError(e.message); });
    api<RunRecord>(`/api/docintel/runs/${runId}`, { quiet: true }).then((r) => {
      if (!alive) return;
      finish(r);
      if (TERMINAL_RUN.includes(r.status)) return;
      source = new EventSource(`${API}/api/docintel/runs/${runId}/events`);
      source.addEventListener("progress", (e) => { if (alive) setRun((cur) => (cur ? { ...cur, status: "running", progress: JSON.parse((e as MessageEvent).data) } : cur)); });
      source.addEventListener("done", (e) => { finish(JSON.parse((e as MessageEvent).data) as RunRecord); source?.close(); });
      source.onerror = () => { source?.close(); void fetchOnce(); }; // the stream dropped: fall back to one plain read, the caller can poll again
    }).catch((e: Error) => { if (alive) setError(e.message); });
    return () => { alive = false; source?.close(); };
  }, [runId]);
  return { run: runId && run?.id === runId ? run : null, error: runId ? error : null };
}

/** Offset pagination state for a list endpoint that answers `{items, total, limit, offset}`. The offset returns to 0 whenever the other params change. */
export function usePaged<T>(path: string | null, params: Record<string, string | number | boolean | undefined | null>, pageSize = 50, intervalMs = 0) {
  const key = JSON.stringify(params);
  const [at, setAt] = useState({ key, offset: 0 });
  const offset = at.key === key ? at.offset : 0;
  const setOffset = useCallback((next: number) => setAt({ key, offset: next }), [key]);
  const q = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) if (v !== undefined && v !== null && v !== "") q.set(k, String(v));
  q.set("limit", String(pageSize));
  q.set("offset", String(offset));
  const res = useFetch<Page<T>>(path ? `${path}?${q}` : null, intervalMs);
  return { ...res, offset, setOffset, pageSize };
}

/** The project of a `[project]` route: loads it once and reloads on demand (counts change as the user works). */
export function useProject(projectId: string): { project: ProjectRecord | null; error: string | null; reload: () => void } {
  const { data, error, reload } = useFetch<ProjectRecord>(`/api/docintel/projects/${encodeURIComponent(projectId)}`);
  return { project: data && data.id === projectId ? data : null, error, reload };
}

/** What the signed-in person may do in Document Intelligence. `null` while the answer is loading, so controls never flash on and off. */
type DocAccess = { read: boolean; run: boolean; manage: boolean; admin: boolean };
export function useDocAccess(): DocAccess | null {
  const me = useFetch<{ permissions?: string[] }>("/api/settings/whoami");
  const perms = me.data?.permissions;
  return useMemo(
    () => (perms ? { read: perms.includes("docintel.read"), run: perms.includes("docintel.run"), manage: perms.includes("docintel.manage"), admin: perms.includes("admin.manage") } : null),
    [perms],
  );
}

/** Debounces a fast changing value (a search box) so the list is not fetched on every key. */
export function useDebounced<T>(value: T, ms = 300): T {
  const [v, setV] = useState(value);
  useEffect(() => { const id = setTimeout(() => setV(value), ms); return () => clearTimeout(id); }, [value, ms]);
  return v;
}

/** Stable callback identity that always calls the latest function. */
export function useLatest<A extends unknown[], R>(fn: (...a: A) => R): (...a: A) => R {
  const ref = useRef(fn);
  useEffect(() => { ref.current = fn; });
  return useCallback((...a: A) => ref.current(...a), []);
}
