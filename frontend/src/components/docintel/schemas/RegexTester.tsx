// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useMemo, useState } from "react";
import { Check, CircleAlert, X } from "lucide-react";
import { TextArea, cx } from "@/components/shell";
import { toJsRegex } from "./fieldModel";

const MAX_MATCHES = 50;

type Hit = { index: number; text: string; groups: (string | undefined)[]; named: [string, string | undefined][] };

/** Runs the pattern over sample text in the browser. Python syntax that JavaScript spells differently is translated first, so the answer matches what the server will find in the common cases. */
export function RegexTester({ pattern, flags = "", group, occurrence, label, perLine }: {
  pattern: string;
  flags?: string;
  /** The pattern checks a whole value (a field pattern), not text a rule searches: each pasted line is one value, so ^ and $ anchor to the line, and no returned value is shown. */
  perLine?: boolean;
  /** The capture group the rule returns; the first group when there is one, else the whole match. */
  group?: string | number | null;
  occurrence?: number | "last";
  label: string;
}) {
  const [sample, setSample] = useState("");
  const compiled = useMemo(() => toJsRegex(pattern, perLine ? `${flags}m` : flags), [pattern, flags, perLine]);

  const hits = useMemo<Hit[]>(() => {
    if (!compiled.re || !sample || !pattern) return [];
    const re = new RegExp(compiled.re.source, compiled.re.flags.includes("g") ? compiled.re.flags : `${compiled.re.flags}g`);
    const out: Hit[] = [];
    for (const m of sample.matchAll(re)) {
      out.push({ index: m.index ?? 0, text: m[0], groups: m.slice(1), named: Object.entries(m.groups ?? {}) });
      if (out.length >= MAX_MATCHES || m[0] === "") break;
    }
    return out;
  }, [compiled, sample, pattern]);

  const picked = occurrence === "last" ? hits.length - 1 : Math.max(0, (typeof occurrence === "number" ? occurrence : 1) - 1);
  const chosen = hits[picked];
  let value: string | undefined;
  if (chosen) {
    if (typeof group === "string" && group !== "" && !/^\d+$/.test(group)) value = chosen.named.find(([n]) => n === group)?.[1];
    else if (group === null || group === undefined || group === "") value = chosen.groups.length > 0 ? chosen.groups[0] : chosen.text;
    else { const n = Number(group); value = n === 0 ? chosen.text : chosen.groups[n - 1]; }
  }

  return (
    <div className="flex flex-col gap-2 rounded-lg border border-[var(--line)] bg-[var(--surface-1)] p-3">
      <TextArea aria-label={`${label}: sample text`} value={sample} onChange={(e) => setSample(e.target.value)} rows={3} placeholder="Paste a line or two from a document to test the pattern" className="font-mono text-[12px]" />
      <div role="status" aria-live="polite" className="text-[12px]">
        {!pattern ? <span className="text-[var(--muted)]">Enter a pattern to test it.</span>
          : compiled.error ? <span className="inline-flex items-start gap-1.5 text-[var(--warn)]"><CircleAlert size={14} className="mt-0.5 shrink-0" />Cannot test here: {compiled.error}</span>
          : !sample ? <span className="text-[var(--muted)]">Paste sample text to see what the pattern finds.</span>
          : hits.length === 0 ? <span className="inline-flex items-center gap-1.5 text-[var(--err)]"><X size={14} />No match</span>
          : (
            <div className="flex flex-col gap-1.5">
              <span className="inline-flex items-center gap-1.5 text-[var(--ok)]"><Check size={14} />{hits.length >= MAX_MATCHES ? `${MAX_MATCHES}+ matches` : hits.length === 1 ? "1 match" : `${hits.length} matches`}</span>
              {chosen && !perLine && (
                <div className="text-[var(--text)]">
                  The rule returns{" "}
                  {value === undefined ? <span className="text-[var(--warn)]">nothing: that group did not take part in the match</span> : <code className="rounded bg-[var(--tag-bg)] px-1 font-mono">{value}</code>}
                </div>
              )}
              <ul className="flex max-h-40 flex-col gap-1 overflow-auto">
                {hits.map((h, i) => (
                  <li key={i} className={cx("rounded border px-2 py-1 font-mono", i === picked ? "border-[var(--accent-line)] bg-[var(--accent-bg)]" : "border-[var(--line)]")}>
                    <span className="text-[var(--muted)]">at {h.index}: </span>{h.text}
                    {h.groups.map((g, gi) => <div key={gi} className="text-[var(--muted)]">group {gi + 1}: <span className="text-[var(--text)]">{g ?? "(not matched)"}</span></div>)}
                    {h.named.map(([n, g]) => <div key={n} className="text-[var(--muted)]">{n}: <span className="text-[var(--text)]">{g ?? "(not matched)"}</span></div>)}
                  </li>
                ))}
              </ul>
            </div>
          )}
        {compiled.translated && !compiled.error && <div className="mt-1 text-[var(--muted)]">Python only syntax was translated for this test.</div>}
      </div>
    </div>
  );
}
