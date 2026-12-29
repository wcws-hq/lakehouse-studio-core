// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useSyncExternalStore } from "react";

/** Per-browser user preferences. The theme key is also read by the pre-paint script in the root layout. */
export type ThemePref = "oled" | "dark" | "light" | "system";
/** What lands in html[data-theme]: "dark" is the soft dark variant, "oled" the true-black default. */
type Theme = "oled" | "dark" | "light";
const THEME_KEY = "ls-theme";
const DENSITY_KEY = "ls-density";
const EDITOR_KEY = "ls-editor";

export const THEME_OPTIONS: { value: ThemePref; label: string }[] = [
  { value: "oled", label: "Dark (OLED black)" },
  { value: "dark", label: "Dark (soft)" },
  { value: "light", label: "Light" },
  { value: "system", label: "Use system default settings" },
];

function resolveTheme(pref: ThemePref): Theme {
  if (pref === "system") return window.matchMedia("(prefers-color-scheme: light)").matches ? "light" : "oled";
  return pref;
}

function readThemePref(): ThemePref {
  const v = window.localStorage.getItem(THEME_KEY);
  return v === "dark" || v === "light" || v === "system" ? v : "oled";
}

/** Table row density: "dense" tightens every shell Table through html[data-density]. */
export type DensityPref = "comfortable" | "dense";

function readDensityPref(): DensityPref {
  return window.localStorage.getItem(DENSITY_KEY) === "dense" ? "dense" : "comfortable";
}

function setDensityPref(pref: DensityPref): void {
  window.localStorage.setItem(DENSITY_KEY, pref);
  if (pref === "dense") document.documentElement.dataset.density = "dense"; else delete document.documentElement.dataset.density;
  window.dispatchEvent(new Event(DENSITY_KEY));
}

function setThemePref(pref: ThemePref): void {
  window.localStorage.setItem(THEME_KEY, pref);
  document.documentElement.dataset.theme = resolveTheme(pref);
  window.dispatchEvent(new Event(THEME_KEY));
}

function subscribe(key: string) {
  return (cb: () => void) => {
    window.addEventListener(key, cb);
    window.addEventListener("storage", cb);
    return () => { window.removeEventListener(key, cb); window.removeEventListener("storage", cb); };
  };
}
const subscribeTheme = subscribe(THEME_KEY);
const subscribeDensity = subscribe(DENSITY_KEY);
const subscribeEditor = subscribe(EDITOR_KEY);

/** Theme preference for a settings control; follows the OS while "system" is selected. */
export function useThemePref(): [ThemePref, (p: ThemePref) => void] {
  const pref = useSyncExternalStore(subscribeTheme, readThemePref, () => "oled" as ThemePref);
  useEffect(() => {
    if (pref !== "system") return;
    const mq = window.matchMedia("(prefers-color-scheme: light)");
    const on = () => { document.documentElement.dataset.theme = resolveTheme("system"); };
    mq.addEventListener("change", on);
    return () => mq.removeEventListener("change", on);
  }, [pref]);
  return [pref, setThemePref];
}

/** Table density preference for a settings control. */
export function useDensityPref(): [DensityPref, (p: DensityPref) => void] {
  const pref = useSyncExternalStore(subscribeDensity, readDensityPref, () => "comfortable" as DensityPref);
  return [pref, setDensityPref];
}

export type EditorPrefs = { fontSize: number; tabSize: number; wordWrap: boolean; minimap: boolean; lineNumbers: boolean };
export const EDITOR_DEFAULTS: EditorPrefs = { fontSize: 14, tabSize: 4, wordWrap: false, minimap: false, lineNumbers: true };

function readEditorPrefs(): EditorPrefs {
  try {
    const raw = JSON.parse(window.localStorage.getItem(EDITOR_KEY) ?? "{}") as Partial<EditorPrefs>;
    return {
      fontSize: Number.isFinite(raw.fontSize) ? Math.min(24, Math.max(10, Number(raw.fontSize))) : EDITOR_DEFAULTS.fontSize,
      tabSize: raw.tabSize === 2 || raw.tabSize === 4 || raw.tabSize === 8 ? raw.tabSize : EDITOR_DEFAULTS.tabSize,
      wordWrap: raw.wordWrap ?? EDITOR_DEFAULTS.wordWrap,
      minimap: raw.minimap ?? EDITOR_DEFAULTS.minimap,
      lineNumbers: raw.lineNumbers ?? EDITOR_DEFAULTS.lineNumbers,
    };
  } catch {
    return EDITOR_DEFAULTS;
  }
}

function writeEditorPrefs(p: EditorPrefs): void {
  window.localStorage.setItem(EDITOR_KEY, JSON.stringify(p));
  window.dispatchEvent(new Event(EDITOR_KEY));
}

/** Monaco editor options for the saved preferences. Spread into the editor `options` prop. */
export function monacoOptions(p: EditorPrefs) {
  return {
    fontSize: p.fontSize,
    tabSize: p.tabSize,
    wordWrap: p.wordWrap ? ("on" as const) : ("off" as const),
    minimap: { enabled: p.minimap },
    lineNumbers: p.lineNumbers ? ("on" as const) : ("off" as const),
  };
}

let editorCache: { raw: string | null; prefs: EditorPrefs } | null = null;
function editorSnapshot(): EditorPrefs {
  const raw = window.localStorage.getItem(EDITOR_KEY);
  if (!editorCache || editorCache.raw !== raw) editorCache = { raw, prefs: readEditorPrefs() };
  return editorCache.prefs;
}

/** Live editor preferences, shared by every editor on the page. */
export function useEditorPrefs(): [EditorPrefs, (p: EditorPrefs) => void] {
  const prefs = useSyncExternalStore(subscribeEditor, editorSnapshot, () => EDITOR_DEFAULTS);
  return [prefs, writeEditorPrefs];
}
