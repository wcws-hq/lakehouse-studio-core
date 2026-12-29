// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { GitMerge } from "lucide-react";
import { Button, Field, Input, Select, TextArea } from "@/components/shell";
import type { Overview } from "../api";
import { post } from "./api";
import { ResultBox, Section, useRun } from "./parts";

type Merged = { version: number; previous_version: number; metrics: Record<string, unknown> };
type ClauseState = { action: string; set: string; condition: string };
const NONE = "none";

/** "status = s.status" per line to {status: "s.status"}. */
function parseSet(text: string): Record<string, string> {
  const out: Record<string, string> = {};
  for (const line of text.split("\n")) {
    const i = line.indexOf("=");
    if (i > 0 && line.slice(i + 1).trim()) out[line.slice(0, i).trim()] = line.slice(i + 1).trim();
  }
  return out;
}

function Clause({ title, state, onChange, options, setHint }: {
  title: string; state: ClauseState; onChange: (s: ClauseState) => void; options: { value: string; label: string }[]; setHint: string;
}) {
  const wantsSet = state.action === "update" || state.action === "insert";
  return (
    <div className="rounded-lg border border-[var(--divider)] p-3">
      <div className="mb-2 flex items-center gap-3">
        <span className="w-[200px] shrink-0 font-semibold">{title}</span>
        <Select value={state.action} aria-label={title} className="w-[220px]" onChange={(action) => onChange({ ...state, action })}
          options={[{ value: NONE, label: "Do nothing" }, ...options]} />
      </div>
      {state.action !== NONE && (
        <div className="flex flex-col gap-2">
          <Field label="Only when (optional)"><Input value={state.condition} onChange={(e) => onChange({ ...state, condition: e.target.value })} placeholder="s.amount > 0" wrapperClassName="w-full" /></Field>
          {wantsSet && (
            <Field label="Set columns" hint={setHint}>
              <TextArea value={state.set} onChange={(e) => onChange({ ...state, set: e.target.value })} rows={3} className="mono" spellCheck={false} />
            </Field>
          )}
        </div>
      )}
    </div>
  );
}

export default function MergeForm({ ov, onChanged }: { ov: Overview; onChanged: () => void }) {
  const [source, setSource] = useState("");
  const [on, setOn] = useState("");
  const [matched, setMatched] = useState<ClauseState>({ action: "update_all", set: "", condition: "" });
  const [notMatched, setNotMatched] = useState<ClauseState>({ action: "insert_all", set: "", condition: "" });
  const [bySource, setBySource] = useState<ClauseState>({ action: NONE, set: "", condition: "" });
  const [evolve, setEvolve] = useState(false);
  const m = useRun<Merged>();

  const clause = (c: ClauseState) => (c.action === NONE ? null : { action: c.action, set: parseSet(c.set), condition: c.condition.trim() || null });
  const any = matched.action !== NONE || notMatched.action !== NONE || bySource.action !== NONE;

  return (
    <Section title="Merge" description={<>Upsert rows from a query into this table: <span className="mono">MERGE INTO {ov.name} AS t USING (source) AS s ON ...</span>. The target is <span className="mono">t</span> and the source is <span className="mono">s</span>.</>}>
      <Field label="Source query"><TextArea value={source} onChange={(e) => setSource(e.target.value)} rows={4} className="mono" spellCheck={false} aria-label="Merge source query" /></Field>
      <Field label="Join condition" hint="Rows are matched when this is true."><Input value={on} onChange={(e) => setOn(e.target.value)} placeholder="t.id = s.id" wrapperClassName="w-full" aria-label="Join condition" /></Field>
      <Clause title="When matched" state={matched} onChange={setMatched} setHint="One per line: column = expression, for example amount = t.amount + s.amount"
        options={[{ value: "update_all", label: "Update all columns" }, { value: "update", label: "Update chosen columns" }, { value: "delete", label: "Delete the row" }]} />
      <Clause title="When not matched" state={notMatched} onChange={setNotMatched} setHint="One per line: column = expression, for example id = s.id. Columns left out are null."
        options={[{ value: "insert_all", label: "Insert all columns" }, { value: "insert", label: "Insert chosen columns" }]} />
      <Clause title="When not matched by source" state={bySource} onChange={setBySource} setHint="One per line: column = expression, for example status = 'closed'"
        options={[{ value: "delete", label: "Delete the row" }, { value: "update", label: "Update chosen columns" }]} />
      <div className="flex flex-wrap items-center gap-3">
        <label className="flex items-center gap-2"><input type="checkbox" checked={evolve} onChange={(e) => setEvolve(e.target.checked)} />Add new columns from the source (schema evolution)</label>
        <Button variant="primary" icon={<GitMerge />} className="ml-auto" loading={m.busy} disabled={!source.trim() || !on.trim() || !any}
          onClick={async () => {
            const r = await m.run(() => post<Merged>(ov, "/merge", {
              source_query: source, predicate: on, evolve_schema: evolve,
              when_matched: clause(matched), when_not_matched: clause(notMatched), when_not_matched_by_source: clause(bySource),
            }));
            if (r) onChanged();
          }}>Merge</Button>
      </div>
      {m.result && <ResultBox title={`Committed version ${m.result.version}`} metrics={m.result.metrics} />}
    </Section>
  );
}
