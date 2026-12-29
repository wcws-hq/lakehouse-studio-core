// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useMemo, useState } from "react";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { api, useLatest } from "../api";

export const PAGE_SIZE = 50;

/** What the Documents tab filters on. `q`, `status`, `language`, `label` and `outcome` go to the server; the whole state lives in the URL. */
type InboxFilters = { q: string; status: string; language: string; label: string; outcome: string; review: boolean; page: number };

const TEXT_KEYS = ["q", "status", "language", "label", "outcome"] as const;

/** Reads the filters from `?q=&status=&language=&label=&outcome=&review=1&page=` and writes them back with `router.replace` (no history entry per keystroke). */
export function useInboxFilters() {
  const params = useSearchParams();
  const router = useRouter();
  const pathname = usePathname();

  const filters = useMemo<InboxFilters>(() => ({
    q: params.get("q") ?? "",
    status: params.get("status") ?? "",
    language: params.get("language") ?? "",
    label: params.get("label") ?? "",
    outcome: params.get("outcome") ?? "",
    review: params.get("review") === "1",
    page: Math.max(1, Math.floor(Number(params.get("page"))) || 1),
  }), [params]);

  /** Changing any filter returns to page 1; pass `page` to move within the result. Stable identity, always reads the current URL. */
  const update = useLatest((patch: Partial<InboxFilters>) => {
    const next = new URLSearchParams(params.toString());
    for (const k of TEXT_KEYS) {
      if (!(k in patch)) continue;
      const v = patch[k] ?? "";
      if (v) next.set(k, v); else next.delete(k);
    }
    if ("review" in patch) { if (patch.review) next.set("review", "1"); else next.delete("review"); }
    if (patch.page && patch.page > 1) next.set("page", String(patch.page)); else next.delete("page");
    const qs = next.toString();
    router.replace(qs ? `${pathname}?${qs}` : pathname, { scroll: false });
  });

  const clear = useLatest(() => router.replace(pathname, { scroll: false }));
  return { filters, update, clear };
}

/** Query string of `GET /projects/{id}/documents` for a set of filters. */
export function listQuery(f: InboxFilters): URLSearchParams {
  const q = new URLSearchParams();
  if (f.q) q.set("q", f.q);
  if (f.status) q.set("status", f.status);
  if (f.language) q.set("language", f.language);
  if (f.label) q.set("label", f.label);
  if (f.outcome) q.set("outcome", f.outcome);
  if (f.review) q.set("needs_review", "true");
  q.set("limit", String(PAGE_SIZE));
  q.set("offset", String((f.page - 1) * PAGE_SIZE));
  return q;
}

export function hasFilters(f: InboxFilters): boolean {
  return !!(f.q || f.status || f.language || f.label || f.outcome || f.review);
}

/**
 * Loads a JSON endpoint and keeps it fresh while `shouldPoll` says so: the next read is scheduled `intervalMs` after the previous one finished, and
 * nothing is read while the tab is hidden (it reads again at once when the tab returns). A change of `path` keeps the old data on screen (`stale`)
 * until the new answer arrives. Write the path as a literal template at the call site so the API wiring check can see it.
 */
export function useLivePage<T>(path: string, shouldPoll: (data: T) => boolean, intervalMs = 3000) {
  const [state, setState] = useState<{ path: string; data: T } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [tick, setTick] = useState(0);
  const poll = useLatest(shouldPoll);

  useEffect(() => {
    let alive = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let last: T | null = null;
    const schedule = () => {
      clearTimeout(timer);
      if (alive && last !== null && poll(last) && document.visibilityState === "visible") timer = setTimeout(load, intervalMs);
    };
    async function load() {
      try {
        const data = await api<T>(path);
        if (!alive) return;
        last = data;
        setState({ path, data });
        setError(null);
      } catch (e) {
        if (!alive) return;
        setError(e instanceof Error ? e.message : String(e));
      }
      schedule();
    }
    const onVisible = () => {
      if (document.visibilityState === "visible" && last !== null && poll(last)) { clearTimeout(timer); void load(); }
    };
    document.addEventListener("visibilitychange", onVisible);
    void load();
    return () => { alive = false; clearTimeout(timer); document.removeEventListener("visibilitychange", onVisible); };
  }, [path, tick, intervalMs, poll]);

  const reload = useLatest(() => setTick((t) => t + 1));
  return { data: state?.data ?? null, stale: !!state && state.path !== path, error, reload };
}

/**
 * The volume path a deep link carries (`?volume=catalog.schema.volume/folder`), read once when the page opens. The parameter is removed from the URL
 * right away so a reload or a shared link does not open the dialog again.
 */
export function useInitialVolume(): string | null {
  const params = useSearchParams();
  const router = useRouter();
  const pathname = usePathname();
  const [initial] = useState(() => params.get("volume"));
  useEffect(() => {
    if (!params.has("volume")) return;
    const next = new URLSearchParams(params.toString());
    next.delete("volume");
    const qs = next.toString();
    router.replace(qs ? `${pathname}?${qs}` : pathname, { scroll: false });
  }, [params, pathname, router]);
  return initial;
}
