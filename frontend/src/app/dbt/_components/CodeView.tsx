// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useMemo } from "react";
import { cx } from "@/components/shell";

const KEYWORDS = new Set(("select from where group by order having join left right inner outer full cross on as and or not in is null like between case when then else end with union all distinct limit offset " +
  "over partition asc desc create table view insert into values update delete set cast true false using exists interval").split(" "));

const TOKEN = /(\{#[\s\S]*?#\})|(\{\{[\s\S]*?\}\}|\{%[\s\S]*?%\})|(--[^\n]*|\/\*[\s\S]*?\*\/)|('(?:[^']|'')*')|(\b\d+(?:\.\d+)?\b)|(\b[A-Za-z_][A-Za-z0-9_]*\b)/g;
const CLASS = ["text-[var(--faint)] italic", "text-[var(--warn)]", "text-[var(--muted)] italic", "text-[var(--ok)]", "text-[var(--accent-text)]"];

type Span = { text: string; cls?: string };

function tokenize(code: string): Span[][] {
  const lines: Span[][] = [[]];
  const push = (text: string, cls?: string) => {
    const parts = text.split("\n");
    parts.forEach((p, i) => {
      if (i > 0) lines.push([]);
      if (p) lines[lines.length - 1].push({ text: p, cls });
    });
  };
  let pos = 0;
  for (const m of code.matchAll(TOKEN)) {
    const at = m.index ?? 0;
    if (at > pos) push(code.slice(pos, at));
    const group = m.findIndex((x, i) => i > 0 && x !== undefined) - 1;
    if (group === 5) push(m[0], KEYWORDS.has(m[0].toLowerCase()) ? "text-[var(--link)]" : undefined);
    else push(m[0], CLASS[group]);
    pos = at + m[0].length;
  }
  if (pos < code.length) push(code.slice(pos));
  return lines;
}

/** Read-only SQL and Jinja viewer with line numbers. */
export default function CodeView({ code }: { code: string }) {
  const lines = useMemo(() => tokenize(code), [code]);
  return (
    <div className="mono min-h-0 overflow-auto py-2 text-[12px] leading-5" role="region" aria-label="Code">
      {lines.map((spans, i) => (
        <div key={i} className="flex whitespace-pre px-3 hover:bg-[var(--hover)]">
          <span className="mr-4 w-8 shrink-0 select-none text-right text-[var(--faint)]">{i + 1}</span>
          <span>{spans.length ? spans.map((s, j) => <span key={j} className={cx(s.cls)}>{s.text}</span>) : " "}</span>
        </div>
      ))}
    </div>
  );
}
