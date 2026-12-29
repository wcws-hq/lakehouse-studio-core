// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { Calculator, Filter, Link2, Pencil, Plus, Rows3 } from "lucide-react";
import { Badge, Button, Dialog, EmptyState, Field, IconButton, Input, Menu, Select, TextArea, type BadgeTone } from "@/components/shell";
import { useSave } from "./spaceApi";
import type { JoinSpec, SqlExpression, VyxSpace } from "./types";
import { tableKey } from "./types";
import { Heading, ListRow } from "./ui";

type Props = { space: VyxSpace; onSpace: (s: VyxSpace) => void; editable: boolean };

const KIND_LABEL: Record<SqlExpression["kind"], string> = { measure: "Measure", filter: "Filter", dimension: "Dimension" };
const KIND_TONE: Record<SqlExpression["kind"], BadgeTone | "violet" | "cyan"> = { measure: "violet", filter: "warn", dimension: "cyan" };
const KIND_ICON = { measure: <Calculator />, filter: <Filter />, dimension: <Rows3 /> };
const KIND_HUE = { measure: "violet", filter: "amber", dimension: "cyan" } as const;
const KIND_HELP: Record<SqlExpression["kind"], { sql: string; hint: string }> = {
  measure: { sql: "SUM(quantity * unit_price)", hint: "An aggregate such as SUM(...), COUNT(DISTINCT ...) or AVG(...)." },
  filter: { sql: "product = 'coffee'", hint: "A condition that can follow WHERE." },
  dimension: { sql: "date_trunc('month', order_date)", hint: "A column or expression to group or slice by. It must not aggregate." },
};

function ExpressionDialog({ space, index, kind, onSpace, onClose }: { space: VyxSpace; index: number | null; kind: SqlExpression["kind"]; onSpace: (s: VyxSpace) => void; onClose: () => void }) {
  const cur = index === null ? null : space.sql_expressions[index];
  const k = cur?.kind ?? kind;
  const [name, setName] = useState(cur?.name ?? "");
  const [sql, setSql] = useState(cur?.sql ?? "");
  const [synonyms, setSynonyms] = useState((cur?.synonyms ?? []).join(", "));
  const [description, setDescription] = useState(cur?.description ?? "");
  const { busy, save } = useSave(onSpace);
  const write = async (items: SqlExpression[], saved: string) => { if (await save(space, { sql_expressions: items }, saved)) onClose(); };
  const entry = (): SqlExpression => ({
    ...(cur?.id ? { id: cur.id } : {}), kind: k, name: name.trim(), sql: sql.trim(), description: description.trim(),
    synonyms: synonyms.split(",").map((s) => s.trim()).filter(Boolean),
  });
  return (
    <Dialog title={cur ? `Edit ${KIND_LABEL[k].toLowerCase()}` : `Add ${KIND_LABEL[k].toLowerCase()}`} width={560} onClose={onClose}
      footer={<>
        {cur && <Button variant="danger" className="mr-auto" disabled={busy} onClick={() => { void write(space.sql_expressions.filter((_, i) => i !== index), `${KIND_LABEL[k]} deleted`); }}>Delete</Button>}
        <Button onClick={onClose}>Cancel</Button>
        <Button variant="primary" loading={busy} disabled={!name.trim() || !sql.trim()}
          onClick={() => { void write(cur ? space.sql_expressions.map((x, i) => (i === index ? entry() : x)) : [...space.sql_expressions, entry()], `${KIND_LABEL[k]} ${cur ? "saved" : "added"}`); }}>{cur ? "Save" : "Add"}</Button>
      </>}>
      <div className="space-y-4">
        <Field label="Name"><Input value={name} maxLength={80} onChange={(e) => setName(e.target.value)} placeholder={k === "measure" ? "Revenue" : k === "filter" ? "Coffee orders" : "Order month"} autoFocus /></Field>
        <Field label="SQL" hint={`${KIND_HELP[k].hint} It may use only columns and tables of this space.`}>
          <TextArea rows={4} value={sql} maxLength={2000} spellCheck={false} onChange={(e) => setSql(e.target.value)} className="mono text-[12px] leading-4" placeholder={KIND_HELP[k].sql} />
        </Field>
        <Field label="Synonyms"><Input value={synonyms} onChange={(e) => setSynonyms(e.target.value)} placeholder="Comma separated, for example sales, turnover" /></Field>
        <Field label="Description"><TextArea rows={2} value={description} maxLength={300} onChange={(e) => setDescription(e.target.value)} placeholder="What this means in your business" /></Field>
      </div>
    </Dialog>
  );
}

/** Measures, filters and dimensions: business terms that Vyx maps to an exact SQL snippet. */
export function SqlExpressionsSection({ space, onSpace, editable }: Props) {
  const [dialog, setDialog] = useState<{ index: number | null; kind: SqlExpression["kind"] } | null>(null);
  const items = space.sql_expressions.map((e, i) => ({ e, i }));
  return (
    <section className="mt-8 border-t border-[var(--divider)] pt-6">
      <Heading title="SQL expressions" subtitle="Define measures, filters and dimensions so Vyx uses your exact business definitions." action={editable && (
        <Menu align="end" trigger={<Button icon={<Plus />}>Add</Button>}
          items={(["measure", "filter", "dimension"] as const).map((kind) => ({ label: KIND_LABEL[kind], icon: KIND_ICON[kind], onSelect: () => setDialog({ index: null, kind }) }))} />
      )} />
      <ul className="mt-3 space-y-2">
        {items.map(({ e, i }) => (
          <ListRow key={e.id ?? i} icon={KIND_ICON[e.kind]} hue={KIND_HUE[e.kind]} disabled={!editable} onClick={() => setDialog({ index: i, kind: e.kind })}
            action={editable && <IconButton size="sm" label={`Edit ${e.name}`} icon={<Pencil />} onClick={() => setDialog({ index: i, kind: e.kind })} />}>
            <span className="flex items-center gap-2"><span className="truncate font-medium">{e.name}</span><Badge tone={KIND_TONE[e.kind]}>{KIND_LABEL[e.kind]}</Badge></span>
            <span className="mono mt-0.5 block truncate text-[12px] text-[var(--muted)]">{e.sql.replace(/\s+/g, " ")}</span>
            {e.synonyms.length > 0 && <span className="mt-0.5 block truncate text-[12px] text-[var(--muted)]">Also called {e.synonyms.join(", ")}</span>}
          </ListRow>
        ))}
      </ul>
      {items.length === 0 && <EmptyState compact art="chart" title="No SQL expressions yet" description="Add a measure such as revenue so every answer calculates it the same way." />}
      {dialog && <ExpressionDialog space={space} index={dialog.index} kind={dialog.kind} onSpace={onSpace} onClose={() => setDialog(null)} />}
    </section>
  );
}

function JoinDialog({ space, index, onSpace, onClose }: { space: VyxSpace; index: number | null; onSpace: (s: VyxSpace) => void; onClose: () => void }) {
  const cur = index === null ? null : space.join_specs[index];
  const names = space.tables.map(([s, t]) => tableKey(s, t));
  const [left, setLeft] = useState(cur?.left ?? names[0] ?? "");
  const [right, setRight] = useState(cur?.right ?? names[1] ?? "");
  const [condition, setCondition] = useState(cur?.condition ?? "");
  const [note, setNote] = useState(cur?.note ?? "");
  const { busy, save } = useSave(onSpace);
  const write = async (items: JoinSpec[], saved: string) => { if (await save(space, { join_specs: items }, saved)) onClose(); };
  const entry = (): JoinSpec => ({ ...(cur?.id ? { id: cur.id } : {}), left, right, condition: condition.trim(), note: note.trim() });
  const options = names.map((n) => ({ value: n, label: n }));
  const lt = left.split(".")[1] ?? "orders";
  const rt = right.split(".")[1] ?? "customers";
  return (
    <Dialog title={cur ? "Edit join" : "Add join"} width={560} onClose={onClose}
      footer={<>
        {cur && <Button variant="danger" className="mr-auto" disabled={busy} onClick={() => { void write(space.join_specs.filter((_, i) => i !== index), "Join deleted"); }}>Delete</Button>}
        <Button onClick={onClose}>Cancel</Button>
        <Button variant="primary" loading={busy} disabled={!condition.trim() || left === right}
          onClick={() => { void write(cur ? space.join_specs.map((x, i) => (i === index ? entry() : x)) : [...space.join_specs, entry()], cur ? "Join saved" : "Join added"); }}>{cur ? "Save" : "Add"}</Button>
      </>}>
      <div className="space-y-4">
        <div className="grid grid-cols-2 gap-3">
          <div><span className="mb-1 block font-medium">Left table</span><Select value={left} onChange={setLeft} options={options} aria-label="Left table" className="w-full" /></div>
          <div><span className="mb-1 block font-medium">Right table</span><Select value={right} onChange={setRight} options={options} aria-label="Right table" className="w-full" /></div>
        </div>
        {left === right && <p className="text-[var(--err)]">Pick two different tables.</p>}
        <Field label="Join condition" hint="Qualify each column with its table name. The condition may compare only columns of these two tables.">
          <TextArea rows={3} value={condition} maxLength={1000} spellCheck={false} onChange={(e) => setCondition(e.target.value)} className="mono text-[12px] leading-4" placeholder={`${lt}.${rt}_id = ${rt}.id`} />
        </Field>
        <Field label="Note"><TextArea rows={2} value={note} maxLength={300} onChange={(e) => setNote(e.target.value)} placeholder="For example: one customer has many orders" /></Field>
      </div>
    </Dialog>
  );
}

/** How the tables of a space relate, so Vyx joins them the way the owner intends. */
export function JoinsSection({ space, onSpace, editable }: Props) {
  const [dialog, setDialog] = useState<number | "new" | null>(null);
  return (
    <section className="mt-8 border-t border-[var(--divider)] pt-6">
      <Heading title="Join relationships" subtitle="Tell Vyx how two tables join. Both tables must belong to this space." action={editable && (
        <Button icon={<Plus />} disabled={space.tables.length < 2 || space.join_specs.length >= 20} onClick={() => setDialog("new")}>Add</Button>
      )} />
      <ul className="mt-3 space-y-2">
        {space.join_specs.map((j, i) => (
          <ListRow key={j.id ?? i} icon={<Link2 />} hue="emerald" disabled={!editable} onClick={() => setDialog(i)}
            action={editable && <IconButton size="sm" label={`Edit join of ${j.left} and ${j.right}`} icon={<Pencil />} onClick={() => setDialog(i)} />}>
            <span className="block truncate font-medium">{j.left} and {j.right}</span>
            <span className="mono mt-0.5 block truncate text-[12px] text-[var(--muted)]">{j.condition.replace(/\s+/g, " ")}</span>
            {j.note && <span className="mt-0.5 block truncate text-[12px] text-[var(--muted)]">{j.note}</span>}
          </ListRow>
        ))}
      </ul>
      {space.join_specs.length === 0 && <EmptyState compact art="list" title="No join relationships yet" description={space.tables.length < 2 ? "Add a second table in Sources to define a join." : undefined} />}
      {dialog !== null && <JoinDialog space={space} index={dialog === "new" ? null : dialog} onSpace={onSpace} onClose={() => setDialog(null)} />}
    </section>
  );
}
