// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useMemo, useSyncExternalStore } from "react";
import type * as monaco from "monaco-editor/esm/vs/editor/editor.api";

type Mode = "oled" | "dark" | "light";

/** Syntax colors stay literal (Monaco takes hex only); one set per brightness of the page theme. */
const SYNTAX: Record<"dark" | "light", { keyword: string; string: string; number: string; comment: string; operator: string; fn: string; ident: string }> = {
  dark: { keyword: "82aaff", string: "8ee0b0", number: "f7c978", comment: "6f7b91", operator: "9aa7bd", fn: "c6a8ff", ident: "e6ebf5" },
  light: { keyword: "1d4ed8", string: "047857", number: "b45309", comment: "667085", operator: "475467", fn: "7c3aed", ident: "0b1220" },
};

const currentMode = (): Mode => {
  const t = document.documentElement.dataset.theme;
  return t === "light" || t === "dark" ? t : "oled";
};

const subscribe = (cb: () => void) => {
  const watch = new MutationObserver(cb);
  watch.observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
  return () => watch.disconnect();
};

/** Hex with an alpha channel: Monaco does not read rgba() or CSS variables. */
const withAlpha = (hex: string, a: number) => `${hex}${Math.round(a * 255).toString(16).padStart(2, "0")}`;

/**
 * Defines the editor theme for the page theme that is active now (surfaces, text and accent come from the design tokens of
 * globals.css, the syntax palette is literal) and returns its name. Safe to call again: it replaces the definition.
 */
function defineLakehouseTheme(m: typeof monaco, mode: Mode = currentMode()): string {
  const css = getComputedStyle(document.documentElement);
  // The stylesheet minifier may shorten a token to #rgb (black is #000); Monaco only takes #rrggbb.
  const v = (name: string) => css.getPropertyValue(name).trim().replace(/^#([0-9a-f])([0-9a-f])([0-9a-f])$/i, "#$1$1$2$2$3$3");
  const light = mode === "light";
  const s = SYNTAX[light ? "light" : "dark"];
  const accent = v("--accent");
  const name = `lakehouse-${mode}`;
  m.editor.defineTheme(name, {
    base: light ? "vs" : "vs-dark",
    inherit: true,
    rules: [
      { token: "", foreground: s.ident },
      { token: "keyword.sql", foreground: s.keyword },
      { token: "string.sql", foreground: s.string },
      { token: "string.escape.sql", foreground: s.number },
      { token: "number.sql", foreground: s.number },
      { token: "comment.sql", foreground: s.comment, fontStyle: "italic" },
      { token: "comment.quote.sql", foreground: s.comment, fontStyle: "italic" },
      { token: "operator.sql", foreground: s.operator },
      { token: "predefined.sql", foreground: s.fn },
      { token: "identifier.quote.sql", foreground: s.ident },
    ],
    colors: {
      "editor.background": v("--bg"),
      "editor.foreground": v("--text"),
      "editor.lineHighlightBackground": v("--bg"),
      "editor.lineHighlightBorder": v("--bg"),
      "editorLineNumber.foreground": v("--faint"),
      "editorLineNumber.activeForeground": v("--accent-text"),
      "editorGutter.background": v("--bg"),
      "editorCursor.foreground": accent,
      "editor.selectionBackground": withAlpha(accent, light ? 0.24 : 0.38),
      "editor.inactiveSelectionBackground": withAlpha(accent, light ? 0.14 : 0.22),
      "editor.findMatchBackground": withAlpha(v("--accent-5"), 0.45),
      "editor.findMatchHighlightBackground": withAlpha(v("--accent-5"), 0.22),
      "editorBracketMatch.background": withAlpha(accent, 0.18),
      "editorBracketMatch.border": withAlpha(accent, 0.5),
      "editorIndentGuide.background1": v("--divider"),
      "editorWidget.background": v("--surface-3"),
      "editorWidget.border": v("--border"),
      "editorWidget.foreground": v("--text"),
      "editorSuggestWidget.background": v("--surface-3"),
      "editorSuggestWidget.border": v("--border"),
      "editorSuggestWidget.foreground": v("--text"),
      "editorSuggestWidget.selectedBackground": v("--surface-4"),
      "editorSuggestWidget.highlightForeground": v("--accent-text"),
      "editorHoverWidget.background": v("--surface-3"),
      "editorHoverWidget.border": v("--border"),
      "input.background": v("--surface-2"),
      "input.border": v("--control-border"),
      "focusBorder": accent,
      "list.hoverBackground": v("--surface-4"),
      "scrollbarSlider.background": withAlpha(v("--scroll-thumb"), 0.7),
      "scrollbarSlider.hoverBackground": v("--scroll-thumb"),
      "diffEditor.insertedTextBackground": withAlpha(v("--ok"), 0.18),
      "diffEditor.removedTextBackground": withAlpha(v("--err"), 0.18),
      "diffEditor.insertedLineBackground": withAlpha(v("--ok"), 0.09),
      "diffEditor.removedLineBackground": withAlpha(v("--err"), 0.09),
    },
  });
  return name;
}

/** The name of the editor theme that matches html[data-theme]; it is redefined from the tokens, and so follows, when the theme changes. */
export function useLakehouseTheme(m: typeof monaco): string {
  const mode = useSyncExternalStore(subscribe, currentMode, () => "oled" as Mode);
  return useMemo(() => defineLakehouseTheme(m, mode), [m, mode]);
}
