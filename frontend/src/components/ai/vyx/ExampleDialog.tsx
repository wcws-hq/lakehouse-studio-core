// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useMemo, useState } from "react";
import { Plus, Trash2 } from "lucide-react";
import { Button, Dialog, Field, IconButton, Input, Select, TextArea } from "@/components/shell";
import { useSave } from "./spaceApi";
import type { ExampleParam, VyxExample, VyxSpace } from "./types";

const GRID = "grid grid-cols-[110px_120px_minmax(0,1fr)_minmax(0,1.4fr)_32px] items-center gap-2";

/** :name placeholders of a statement, in order of first use. Strings, quoted identifiers and comments are skipped; `::type` casts are not placeholders. */
function placeholdersOf(sql: string): string[] {
  const code = sql.replace(/'(?:[^']|'')*'|"(?:[^"]|"")*"|--[^\n]*|\/\*[\s\S]*?\*\//g, " ");
  return [...new Set([...code.matchAll(/(?<![:\w]):([A-Za-z_]\w*)/g)].map((m) => m[1]))];
}

/** Add, edit or delete one example query. Examples are certified answers; a placeholder such as :region turns one into a parameterized (trusted) query. */
export default function ExampleDialog({ space, index, editable, onSpace, onClose }: { space: VyxSpace; index: number | null; editable: boolean; onSpace: (s: VyxSpace) => void; onClose: () => void }) {
  const cur = index === null ? null : space.example_sqls[index];
  const [question, setQuestion] = useState(cur?.question ?? "");
  const [sql, setSql] = useState(cur?.sql ?? "");
  const [guidance, setGuidance] = useState(cur?.usage_guidance ?? "");
  const [params, setParams] = useState<ExampleParam[]>(cur?.parameters ?? []);
  const { busy, save } = useSave(onSpace);
  const used = useMemo(() => placeholdersOf(sql), [sql]);
  const undeclared = used.filter((n) => !params.some((p) => p.name === n));
  const unused = params.filter((p) => !used.includes(p.name));
  const set = (i: number, patch: Partial<ExampleParam>) => setParams(params.map((p, j) => (j === i ? { ...p, ...patch } : p)));
  const write = async (examples: VyxExample[], saved: string) => { if (await save(space, { example_sqls: examples }, saved)) onClose(); };
  const entry = (): VyxExample => ({
    question: question.trim(), sql: sql.trim(), ...(params.length ? { parameters: params.map((p) => ({ ...p, name: p.name.trim() })) } : {}),
    ...(guidance.trim() ? { usage_guidance: guidance.trim() } : {}),
  });
  return (
    <Dialog title={cur ? (editable ? "Edit example" : "Example") : "Add example"} width={720} onClose={onClose}
      footer={<>
        {cur && editable && <Button variant="danger" className="mr-auto" disabled={busy} onClick={() => { void write(space.example_sqls.filter((_, i) => i !== index), "Example deleted"); }}>Delete</Button>}
        <Button onClick={onClose}>{editable ? "Cancel" : "Close"}</Button>
        {editable && (
          <Button variant="primary" loading={busy} disabled={!question.trim() || !sql.trim() || undeclared.length > 0 || unused.length > 0}
            onClick={() => { void write(cur ? space.example_sqls.map((x, i) => (i === index ? entry() : x)) : [...space.example_sqls, entry()], cur ? "Example saved" : "Example added"); }}>{cur ? "Save" : "Add"}</Button>
        )}
      </>}>
      <div className="space-y-4">
        <Field label="Question"><TextArea rows={2} value={question} maxLength={500} readOnly={!editable} onChange={(e) => setQuestion(e.target.value)} placeholder="For example: What was revenue for a franchise last month?" /></Field>
        <Field label="SQL answer"><TextArea rows={9} value={sql} maxLength={20000} spellCheck={false} readOnly={!editable} onChange={(e) => setSql(e.target.value)} className="mono text-[12px] leading-4" placeholder="select ... where franchise = :franchise" /></Field>

        <div>
          <div className="flex items-center">
            <span className="flex-1 font-medium">Parameters</span>
            {editable && <Button size="sm" icon={<Plus />} disabled={params.length >= 10} onClick={() => setParams([...params, { name: "", type: "string", default: "", description: "" }])}>Add parameter</Button>}
          </div>
          <p className="mt-1 text-[12px] text-[var(--muted)]">Examples are certified answers: when a question matches one, Vyx runs it directly and marks the answer Trusted. Use :name in the SQL for a value that changes with the question, then declare it here.</p>
          {editable && undeclared.map((n) => (
            <div key={n} role="alert" className="mt-2 flex items-center gap-2 rounded-lg border border-[var(--accent-5-line)] bg-[var(--warn-bg)] px-3 py-1.5">
              <span className="min-w-0 flex-1 text-[var(--warn)]">The SQL uses :{n} but it is not declared.</span>
              <Button size="sm" onClick={() => setParams([...params, { name: n, type: "string", default: "", description: "" }])}>Declare :{n}</Button>
            </div>
          ))}
          {params.length > 0 && (
            <div className="mt-2 space-y-2">
              <div className={`${GRID} text-[12px] font-medium text-[var(--muted)]`}><span>Name</span><span>Type</span><span>Default</span><span>Description</span><span /></div>
              {params.map((p, i) => (
                <div key={i} className={GRID}>
                  <Input value={p.name} maxLength={40} readOnly={!editable} aria-label={`Parameter ${i + 1} name`} onChange={(e) => set(i, { name: e.target.value })} className="mono" invalid={!used.includes(p.name)} />
                  <Select value={p.type} disabled={!editable} aria-label={`Parameter ${p.name || i + 1} type`} onChange={(v) => set(i, { type: v as ExampleParam["type"] })} className="min-w-0"
                    options={[{ value: "string", label: "String" }, { value: "number", label: "Number" }, { value: "date", label: "Date" }]} />
                  <Input value={p.default} readOnly={!editable} maxLength={200} aria-label={`Parameter ${p.name || i + 1} default`} placeholder={p.type === "date" ? "2025-01-31" : p.type === "number" ? "0" : "No default"} onChange={(e) => set(i, { default: e.target.value })} />
                  <Input value={p.description} readOnly={!editable} maxLength={200} aria-label={`Parameter ${p.name || i + 1} description`} placeholder="Optional" onChange={(e) => set(i, { description: e.target.value })} />
                  {editable ? <IconButton size="sm" label={`Remove parameter ${p.name || i + 1}`} icon={<Trash2 />} onClick={() => setParams(params.filter((_, j) => j !== i))} /> : <span />}
                </div>
              ))}
              {unused.length > 0 && <p className="text-[var(--err)]">{unused.map((p) => p.name || "(unnamed)").join(", ")} {unused.length === 1 ? "is" : "are"} not used in the SQL. Use it as :{unused[0].name || "name"} or remove it.</p>}
            </div>
          )}
        </div>

        <Field label="Usage guidance" hint="The SQL is checked against the tables of this space when you save.">
          <TextArea rows={2} value={guidance} maxLength={500} readOnly={!editable} onChange={(e) => setGuidance(e.target.value)} placeholder="When should Vyx use this query? For example: when a question names one franchise" />
        </Field>
      </div>
    </Dialog>
  );
}
