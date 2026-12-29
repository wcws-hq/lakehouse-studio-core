// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { FlaskConical, Plus, Trash2 } from "lucide-react";
import { useState } from "react";
import { api } from "@/app/lib";
import { Button, IconButton, Input, TextArea } from "@/components/shell";
import {
  GOV_API, MAX_CUSTOM_PATTERNS, MAX_PATTERN_CHARS, MAX_PATTERN_NAME, PATTERN_NAME_RE, type CustomPattern, type PolicyBody, type TestPromptOut,
} from "../types";

type Probe = { index: number; matches: string[] } | { index: number; error: string };

/** The draft with only this one pattern switched on, so a test shows exactly what the pattern finds (the server compiles it, so the answer matches what the guard does). */
function probeBody(body: PolicyBody, pattern: CustomPattern): PolicyBody {
  return { ...body, dlp: { ...body.dlp, mode: "warn", apply_to: "all", presidio_entities: [], secrets: false, credit_cards: false, custom: [pattern] } };
}

function nameProblem(rows: CustomPattern[], i: number): string | null {
  const name = rows[i].name;
  if (name === "") return "Give the pattern a name.";
  if (!PATTERN_NAME_RE.test(name)) return "Start with a letter, then use letters, digits and underscores.";
  if (rows.some((r, j) => j !== i && r.name === name)) return "Another pattern already has this name.";
  return null;
}

/** Custom regular expressions the guard looks for, one row each, with a name check and a test box that runs the pattern on the server. */
export default function CustomPatterns({ body, rows, errors, onChange }: { body: PolicyBody; rows: CustomPattern[]; errors: Map<string, string>; onChange: (rows: CustomPattern[]) => void }) {
  const [sample, setSample] = useState("");
  const [probe, setProbe] = useState<Probe | null>(null);
  const [testing, setTesting] = useState<number | null>(null);

  const edit = (i: number, patch: Partial<CustomPattern>) => { setProbe(null); onChange(rows.map((r, j) => (j === i ? { ...r, ...patch } : r))); };

  async function test(i: number) {
    setTesting(i);
    setProbe(null);
    try {
      const out = await api<TestPromptOut>(`${GOV_API}/test-prompt`, { method: "POST", quiet: true, body: JSON.stringify({ texts: [sample], body: probeBody(body, rows[i]) }) });
      setProbe({ index: i, matches: out.findings.map((f) => sample.slice(f.start, f.end)) });
    } catch (e) {
      setProbe({ index: i, error: e instanceof Error ? e.message : "The test failed." });
    }
    setTesting(null);
  }

  return (
    <div className="space-y-3">
      {rows.length === 0 && <p className="text-[13px] text-[var(--muted)]">No custom patterns. Add one to catch values only your organisation uses, such as customer or ticket numbers.</p>}
      {rows.map((r, i) => {
        const nameError = nameProblem(rows, i) ?? errors.get(`dlp.custom.${i}.name`);
        const patternError = errors.get(`dlp.custom.${i}.pattern`);
        return (
          <div key={i} className="space-y-1.5 rounded-lg border border-[var(--line)] bg-[var(--surface-2)] p-3">
            <div className="flex items-start gap-2">
              <div className="w-[190px] shrink-0">
                <Input aria-label={`Pattern ${i + 1} name`} value={r.name} maxLength={MAX_PATTERN_NAME} placeholder="Name" invalid={!!nameError} onChange={(e) => edit(i, { name: e.target.value })} />
              </div>
              <div className="min-w-0 flex-1">
                <Input aria-label={`Pattern ${i + 1} regular expression`} className="mono" value={r.pattern} maxLength={MAX_PATTERN_CHARS} placeholder="Regular expression, for example CUST-[0-9]{6}"
                  invalid={!!patternError} onChange={(e) => edit(i, { pattern: e.target.value })} wrapperClassName="w-full" />
              </div>
              <Button size="sm" className="mt-1" icon={<FlaskConical />} loading={testing === i} disabled={sample === "" || r.pattern === "" || testing !== null} onClick={() => void test(i)}>Test</Button>
              <IconButton size="sm" className="mt-1" label={`Remove pattern ${r.name || i + 1}`} icon={<Trash2 />} onClick={() => { setProbe(null); onChange(rows.filter((_, j) => j !== i)); }} />
            </div>
            {(nameError || patternError) && <p role="alert" className="text-[12px] text-[var(--err)]">{nameError ?? patternError}</p>}
            {probe?.index === i && "matches" in probe && (
              <p role="status" className="text-[12px]">
                {probe.matches.length === 0 ? "No match in the sample text." : <>Found {probe.matches.length} {probe.matches.length === 1 ? "match" : "matches"}: <span className="mono">{probe.matches.map((m) => `"${m}"`).join(", ")}</span></>}
              </p>
            )}
            {probe?.index === i && "error" in probe && <p role="alert" className="text-[12px] text-[var(--err)]">{probe.error}</p>}
          </div>
        );
      })}
      {rows.length > 0 && (
        <label className="block">
          <span className="mb-1 block text-[12px] font-medium text-[var(--muted)]">Sample text for the Test buttons. It is sent only to the test endpoint of this workspace.</span>
          <TextArea rows={2} value={sample} onChange={(e) => { setSample(e.target.value); setProbe(null); }} placeholder="Paste text that should or should not match" />
        </label>
      )}
      <Button size="sm" icon={<Plus />} disabled={rows.length >= MAX_CUSTOM_PATTERNS} onClick={() => onChange([...rows, { name: "", pattern: "" }])}>Add pattern</Button>
      {rows.length >= MAX_CUSTOM_PATTERNS && <p className="text-[12px] text-[var(--muted)]">A policy holds at most {MAX_CUSTOM_PATTERNS} custom patterns.</p>}
    </div>
  );
}
