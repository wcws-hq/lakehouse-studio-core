// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useCallback, useMemo, useSyncExternalStore } from "react";

const FILES_STORAGE_KEY = "lakehouse.editor.files";

export type FilesRoot = "home" | "shared" | "git-folders" | "favorites" | "trash";
export type FilesSort = "name" | "name-desc" | "modified";
type FilesPrefs = { root: FilesRoot; tree: boolean; folder: string; expanded: string[]; sort: FilesSort };

const DEFAULTS: FilesPrefs = { root: "home", tree: true, folder: "home", expanded: [], sort: "name" };
const ROOTS: FilesRoot[] = ["home", "shared", "git-folders", "favorites", "trash"];
const SORTS: FilesSort[] = ["name", "name-desc", "modified"];

const listeners = new Set<() => void>();
const subscribe = (l: () => void) => {
  listeners.add(l);
  window.addEventListener("storage", l);
  return () => { listeners.delete(l); window.removeEventListener("storage", l); };
};

/** Holds the preferences for this page load when localStorage rejects writes. */
let fallback: string | null = null;
const snapshot = () => {
  if (fallback !== null) return fallback;
  try { return localStorage.getItem(FILES_STORAGE_KEY) ?? ""; } catch { return ""; }
};

function parse(raw: string): FilesPrefs {
  if (!raw) return DEFAULTS;
  try {
    const p = JSON.parse(raw) as Partial<FilesPrefs>;
    const root = ROOTS.includes(p.root as FilesRoot) ? (p.root as FilesRoot) : DEFAULTS.root;
    return {
      root,
      tree: typeof p.tree === "boolean" ? p.tree : DEFAULTS.tree,
      folder: typeof p.folder === "string" && p.folder ? p.folder : root,
      expanded: Array.isArray(p.expanded) ? p.expanded.filter((x): x is string => typeof x === "string") : [],
      sort: SORTS.includes(p.sort as FilesSort) ? (p.sort as FilesSort) : DEFAULTS.sort,
    };
  } catch { return DEFAULTS; }
}

/** Panel preferences (root, tree view, current folder, expanded folders, sort), remembered in localStorage and shared across mounts. */
export function useFilesPrefs(): [FilesPrefs, (patch: Partial<FilesPrefs>) => void] {
  const raw = useSyncExternalStore(subscribe, snapshot, () => "");
  const prefs = useMemo(() => parse(raw), [raw]);
  const update = useCallback((patch: Partial<FilesPrefs>) => {
    const next = JSON.stringify({ ...parse(snapshot()), ...patch });
    try { localStorage.setItem(FILES_STORAGE_KEY, next); } catch { fallback = next; }
    listeners.forEach((l) => l());
  }, []);
  return [prefs, update];
}
