// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useSyncExternalStore } from "react";

/**
 * Persisted shell UI state: whether the sidebar is collapsed and which sidebar sections are folded.
 * Stored in localStorage and shared between the top bar toggle, the sidebar and the layout through a tiny store.
 */
const KEY_COLLAPSED = "ls-nav-collapsed";
const KEY_FOLDED = "ls-nav-folded";

const listeners = new Set<() => void>();
const emit = () => listeners.forEach((l) => l());
const subscribe = (l: () => void) => {
  listeners.add(l);
  window.addEventListener("storage", l);
  return () => { listeners.delete(l); window.removeEventListener("storage", l); };
};

function read(key: string): string {
  try { return localStorage.getItem(key) ?? ""; } catch { return ""; }
}
function write(key: string, value: string) {
  try { localStorage.setItem(key, value); } catch { /* storage unavailable: state lasts for this tab only */ }
  emit();
}

function useNavCollapsed(): [boolean, (v: boolean) => void] {
  const v = useSyncExternalStore(subscribe, () => read(KEY_COLLAPSED), () => "");
  return [v === "1", (next) => write(KEY_COLLAPSED, next ? "1" : "0")];
}

export function useFoldedSections(): [Set<string>, (id: string) => void] {
  const raw = useSyncExternalStore(subscribe, () => read(KEY_FOLDED), () => "");
  const set = new Set(raw ? raw.split(",") : []);
  return [set, (id) => {
    const next = new Set(set);
    if (next.has(id)) next.delete(id); else next.add(id);
    write(KEY_FOLDED, [...next].join(","));
  }];
}

/** Tailwind's `sm` and `md` breakpoints: the top bar compacts below `sm`, the sidebar becomes an overlay drawer below `md`. */
const QUERIES = { sm: "(width < 40rem)", md: "(width < 48rem)" } as const;
const mediaSubscribers = Object.fromEntries(Object.entries(QUERIES).map(([bp, q]) => [bp, (l: () => void) => {
  const mq = window.matchMedia(q);
  mq.addEventListener("change", l);
  return () => mq.removeEventListener("change", l);
}])) as Record<keyof typeof QUERIES, (l: () => void) => () => void>;

/** True while the viewport is narrower than the breakpoint. Server and first render report false. */
export function useBelow(bp: keyof typeof QUERIES): boolean {
  return useSyncExternalStore(mediaSubscribers[bp], () => window.matchMedia(QUERIES[bp]).matches, () => false);
}

let editorNavOpen = false;
let drawerOpen = false;
export function closeNavDrawer() {
  if (!drawerOpen) return;
  drawerOpen = false;
  emit();
}
/**
 * Effective collapsed state for the current route. Editor routes start collapsed regardless of the saved preference;
 * pressing the toggle there opens the sidebar for as long as you stay on editor routes.
 * Below the `md` breakpoint the sidebar is an overlay drawer: it starts closed on every route, the toggle opens and closes it,
 * and neither the saved preference nor the editor state is read or written there, so resizing back to a wide window restores them.
 */
export function useNavLayout(editorRoute: boolean): { collapsed: boolean; narrow: boolean; toggle: () => void } {
  const [saved, setSaved] = useNavCollapsed();
  const open = useSyncExternalStore(subscribe, () => editorNavOpen, () => false);
  const drawer = useSyncExternalStore(subscribe, () => drawerOpen, () => false);
  const narrow = useBelow("md");
  const collapsed = narrow ? !drawer : editorRoute ? !open : saved;
  return {
    collapsed,
    narrow,
    toggle: () => {
      if (narrow) { drawerOpen = !drawerOpen; emit(); }
      else if (editorRoute) { editorNavOpen = !editorNavOpen; emit(); }
      else setSaved(!saved);
    },
  };
}
