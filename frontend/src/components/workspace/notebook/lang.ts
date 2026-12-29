// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import type { CellLanguage, NotebookCell } from "../types";

const MAGICS: Record<string, CellLanguage> = { "%sql": "sql", "%md": "markdown", "%md-sandbox": "markdown", "%python": "python" };

/**
 * The language a cell runs in and its source without a leading %sql, %md or %python line (text after the magic on that line
 * stays). Any other magic (%sh, %run, ...) keeps the whole source in a Python cell; the kernel runs or explains it.
 * Mirrors backend/app/kernel/magics.py.
 */
export function resolveCell(cell: Pick<NotebookCell, "language" | "source">): { language: CellLanguage; code: string; magic: boolean } {
  if (cell.language === "markdown") return { language: "markdown", code: cell.source, magic: false };
  const nl = cell.source.indexOf("\n");
  const first = (nl < 0 ? cell.source : cell.source.slice(0, nl)).trim();
  const word = first.startsWith("%") ? first.split(/\s+/, 1)[0].toLowerCase() : "";
  const language = MAGICS[word];
  if (language) {
    const inline = first.slice(word.length).trim();
    const rest = nl < 0 ? "" : cell.source.slice(nl + 1);
    return { language, code: inline && rest ? `${inline}\n${rest}` : inline || rest, magic: true };
  }
  if (word) return { language: "python", code: cell.source, magic: false };
  return { language: cell.language, code: cell.source, magic: false };
}

/** Why a %sh cell cannot be run by a role without shell.execute. The server refuses it too, with an error result on the cell, which covers a %sh reached through %run. */
export const SHELL_REASON = "%sh cells need the shell.execute permission, which your role does not include. Ask a workspace administrator to grant it. Python and SQL cells are not affected.";

/** A cell whose first line is the %sh magic (the server checks this and any %sh in a notebook it runs with %run). */
export function isShellCell(source: string): boolean {
  const first = source.slice(0, source.includes("\n") ? source.indexOf("\n") : undefined).trim();
  return first.startsWith("%") && first.split(/\s+/, 1)[0].toLowerCase() === "%sh";
}

export const LANGUAGE_LABEL: Record<CellLanguage, string> = { python: "Python", sql: "SQL", markdown: "Markdown" };

export function newCell(language: CellLanguage): NotebookCell {
  return { id: crypto.randomUUID().slice(0, 8), language, source: "", output: null };
}

export function cellTitle(cell: NotebookCell, index: number): string {
  if (cell.title) return cell.title;
  if (resolveCell(cell).language === "markdown") {
    const heading = /^#{1,6}\s+(.+)$/m.exec(resolveCell(cell).code)?.[1];
    if (heading) return heading;
  }
  return `Cell ${index + 1}`;
}


export function relativeTime(ms: number, now = Date.now()): string {
  const s = Math.max(0, Math.round((now - ms) / 1000));
  if (s < 5) return "Just now";
  if (s < 60) return `${s} seconds ago`;
  const units: [number, string][] = [[60, "minute"], [3600, "hour"], [86400, "day"], [86400 * 30, "month"], [86400 * 365, "year"]];
  let label = "minute", size = 60;
  for (const [n, name] of units) if (s >= n) { size = n; label = name; }
  const v = Math.floor(s / size);
  return `${v} ${label}${v === 1 ? "" : "s"} ago`;
}

export function formatRuntime(ms: number): string {
  if (ms < 1000) return `${ms}ms`;
  if (ms < 60_000) return `${(ms / 1000).toFixed(ms < 10_000 ? 3 : 1)}s`;
  return `${Math.floor(ms / 60_000)}m ${Math.round((ms % 60_000) / 1000)}s`;
}

export function shortDuration(ms: number): string {
  const s = Math.max(1, Math.round(ms / 1000));
  if (s < 60) return `${s}s`;
  return `${Math.floor(s / 60)}m ${s % 60}s`;
}

const BIDI_CONTROLS = /[\u202A-\u202E\u2066-\u2069]/g;

/** Output text with bidirectional override characters written out as <U+202E>, so a program cannot make its output read in a different order than it is stored. */
export function showBidiControls(text: string): string {
  return text.replace(BIDI_CONTROLS, (c) => `<U+${c.charCodeAt(0).toString(16).toUpperCase()}>`);
}

const IS_MAC = typeof navigator !== "undefined" && /Mac|iPhone|iPad/.test(navigator.platform);
export const MOD = IS_MAC ? "⌘" : "Ctrl";
export const ALT = IS_MAC ? "Option" : "Alt";
