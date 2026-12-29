// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useCallback, useEffect, useState, useSyncExternalStore } from "react";
import { api } from "@/app/lib";

/**
 * The people and group picker API (`GET /api/directory/principals`). Everyone signed in may use it; it never lists the directory: a search needs 2 or more
 * characters and answers at most 10 rows of id, display name and username (a group: id and name). The full lists under /api/settings need identity.read.
 */
export type DirectoryKind = "user" | "group" | "service_principal";
export type DirectoryEntry = { kind: DirectoryKind; id: string; name: string; username?: string };

export const DIRECTORY_MIN_CHARS = 2;
export const DIRECTORY_RESULTS = 10;
const DEBOUNCE_MS = 250;
const LOOKUP_MAX = 50;
const BASE = "/api/directory/principals";
const enc = encodeURIComponent;

export const directoryKey = (e: Pick<DirectoryEntry, "kind" | "id">) => `${e.kind}:${e.id}`;

/** One page of matches for `text` (trimmed, at least DIRECTORY_MIN_CHARS characters). */
export function searchDirectory(text: string, kinds: DirectoryKind[], signal?: AbortSignal): Promise<DirectoryEntry[]> {
  return api<DirectoryEntry[]>(`${BASE}?q=${enc(text)}&kinds=${kinds.join(",")}&limit=${DIRECTORY_RESULTS}`, { signal });
}

// ------------------------------------------------------------------------------------------------------------------------------ typeahead

export type DirectorySearch = {
  /** The trimmed text that was searched. */
  query: string;
  /** True while there are fewer than DIRECTORY_MIN_CHARS characters: nothing is asked of the server. */
  tooShort: boolean;
  items: DirectoryEntry[];
  loading: boolean;
  error: string | null;
};

/** Debounced search as the person types: waits for a pause, drops answers to older text, and never searches for fewer than 2 characters. */
export function useDirectorySearch(text: string, kinds: DirectoryKind[]): DirectorySearch {
  const query = text.trim();
  const kindList = kinds.join(",");
  const key = `${kindList}|${query}`;
  const tooShort = query.length < DIRECTORY_MIN_CHARS;
  const [settled, setSettled] = useState<{ key: string; items: DirectoryEntry[]; error: string | null } | null>(null);

  useEffect(() => {
    if (tooShort) return;
    const ctl = new AbortController();
    const timer = setTimeout(() => {
      searchDirectory(query, kindList.split(",") as DirectoryKind[], ctl.signal).then(
        (items) => { remember(items); setSettled({ key, items, error: null }); },
        (e: unknown) => { if (!ctl.signal.aborted) setSettled({ key, items: [], error: e instanceof Error ? e.message : "The search failed. Try again." }); },
      );
    }, DEBOUNCE_MS);
    return () => { clearTimeout(timer); ctl.abort(); };
  }, [key, query, kindList, tooShort]);

  const current = !tooShort && settled?.key === key ? settled : null;
  return { query, tooShort, items: current?.items ?? [], loading: !tooShort && current === null, error: current?.error ?? null };
}

// ----------------------------------------------------------------------------------------------------------------------- username to name

const names = new Map<string, string>(); // username -> display name (the username itself once a lookup found nobody)
const waiting = new Set<string>();
const listeners = new Set<() => void>();
let version = 0;
let timer: number | null = null;

function publish() {
  version += 1;
  listeners.forEach((l) => l());
}

function remember(entries: DirectoryEntry[]) {
  let changed = false;
  for (const e of entries) {
    if (e.username && names.get(e.username) !== e.name) { names.set(e.username, e.name); changed = true; }
  }
  if (changed) publish();
}

async function flush() {
  timer = null;
  const batch = [...waiting].slice(0, LOOKUP_MAX);
  batch.forEach((u) => waiting.delete(u));
  if (waiting.size > 0) timer = window.setTimeout(() => void flush(), 0);
  if (batch.length === 0) return;
  try {
    const found = await api<DirectoryEntry[]>(`${BASE}?usernames=${enc(batch.join(","))}&kinds=user,service_principal`);
    remember(found);
  } catch {
    // a name that cannot be looked up is shown as its username
  }
  let changed = false;
  for (const u of batch) if (!names.has(u)) { names.set(u, u); changed = true; }
  if (changed) publish();
}

function want(username: string) {
  if (typeof window === "undefined") return;
  waiting.add(username);
  if (timer === null) timer = window.setTimeout(() => void flush(), 40);
}

/**
 * Turns a username into the display name the directory knows, for screens that hold usernames (assignees, owners). The name appears once a batched lookup answers;
 * until then, and for a person the directory does not know, the username is shown.
 */
export function useDirectoryNames(): (username: string | null | undefined) => string {
  const seen = useSyncExternalStore((cb) => { listeners.add(cb); return () => { listeners.delete(cb); }; }, () => version, () => 0);
  return useCallback((username) => {
    if (!username) return "";
    const known = names.get(username);
    if (known !== undefined) return known;
    want(username);
    return username;
    // `seen` is the cache version: a new resolver identity makes memoised consumers pick up names that arrived since
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [seen]);
}

/** Entries of the picker for ids a screen already holds (a saved list of viewers, for instance), so it can show names. Unknown and inactive ids are left out. */
export function useDirectoryIds(ids: string[], kinds: DirectoryKind[]): { entries: Map<string, DirectoryEntry>; loading: boolean; error: string | null } {
  const wanted = [...new Set(ids)].slice(0, LOOKUP_MAX).sort().join(",");
  const kindList = kinds.join(",");
  const key = `${kindList}|${wanted}`;
  const [settled, setSettled] = useState<{ key: string; entries: Map<string, DirectoryEntry>; error: string | null } | null>(null);
  useEffect(() => {
    if (!wanted) return;
    let alive = true;
    api<DirectoryEntry[]>(`${BASE}?ids=${enc(wanted)}&kinds=${kindList}`).then(
      (found) => { if (alive) setSettled({ key, entries: new Map(found.map((e) => [e.id, e])), error: null }); },
      (e: unknown) => { if (alive) setSettled({ key, entries: new Map(), error: e instanceof Error ? e.message : "Names could not be loaded." }); },
    );
    return () => { alive = false; };
  }, [key, wanted, kindList]);
  const fresh = wanted && settled?.key === key ? settled : null;
  return { entries: settled?.entries ?? new Map(), loading: !!wanted && fresh === null, error: fresh?.error ?? null }; // names found for an earlier list stay while a changed list loads
}
