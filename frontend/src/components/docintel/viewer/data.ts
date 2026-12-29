// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useCallback, useEffect, useState } from "react";
import { api, fetchText } from "../api";
import type { DocumentRow, Page, ParsedDocument, RunRecord } from "../types";

const POLL_MS = 2000;

type Loaded<T> = { path: string; data: T | null; error: string | null };

/**
 * Fetches one endpoint. Unlike a plain fetch hook it never answers with the data of an earlier path: when `path` changes the result is
 * empty until the new one arrives, and a reload keeps the old data on screen until the new one replaces it. `null` idles. `asText` reads a text
 * endpoint (markdown, plain text) instead of JSON, with T = string. Write the path as a literal at the call site so scripts/smoke.py can wire it.
 */
export function useResource<T>(path: string | null, asText = false): { data: T | null; error: string | null; loading: boolean; reload: () => void } {
  const [state, setState] = useState<Loaded<T> | null>(null);
  const [tick, setTick] = useState(0);
  useEffect(() => {
    if (!path) return;
    let alive = true;
    (asText ? (fetchText(path) as Promise<T>) : api<T>(path, { quiet: true }))
      .then((data) => { if (alive) setState({ path, data, error: null }); })
      .catch((e: Error) => { if (alive) setState((s) => ({ path, data: s && s.path === path ? s.data : null, error: e.message })); });
    return () => { alive = false; };
  }, [path, asText, tick]);
  const reload = useCallback(() => setTick((t) => t + 1), []);
  const current = state && state.path === path ? state : null;
  return { data: current?.data ?? null, error: current?.error ?? null, loading: path !== null && !current, reload };
}

/** Calls `reload` every couple of seconds while `active` (a run or a parse is in flight). */
function usePoll(active: boolean, reload: () => void, ms = POLL_MS): void {
  useEffect(() => {
    if (!active) return;
    const t = setInterval(reload, ms);
    return () => clearInterval(t);
  }, [active, reload, ms]);
}

/** The document, its parsed model and its runs. The parsed model is only requested once parsing finished (asking earlier would start a parse). */
export function useDocumentData(documentId: string) {
  const id = encodeURIComponent(documentId);
  const rec = useResource<DocumentRow>(`/api/docintel/documents/${id}`);
  const record = rec.data;
  usePoll(record?.status === "parsing", rec.reload);
  const parsed = useResource<ParsedDocument>(record?.status === "parsed" ? `/api/docintel/documents/${id}/parsed` : null);
  const runs = useResource<Page<RunRecord>>(`/api/docintel/documents/${id}/runs?limit=100`);
  const items = runs.data?.items ?? [];
  usePoll(items.some((r) => r.status === "queued" || r.status === "running"), runs.reload);
  return {
    record, recordError: rec.error, reloadRecord: rec.reload,
    parsed: parsed.data, parsedLoading: parsed.loading, parsedError: parsed.error, reloadParsed: parsed.reload,
    runs: items, runsLoading: runs.loading, runsError: runs.error, reloadRuns: runs.reload,
  };
}

/** One run with its results; follows it while it is queued or running. */
export function useRunRecord(runId: string | null) {
  const res = useResource<RunRecord>(runId ? `/api/docintel/runs/${encodeURIComponent(runId)}` : null);
  usePoll(res.data?.status === "queued" || res.data?.status === "running", res.reload);
  return res;
}
