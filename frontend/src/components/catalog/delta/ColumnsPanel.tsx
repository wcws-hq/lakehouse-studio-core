// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useRef, useState, type ReactNode } from "react";
import { Maximize2, Pencil, Plus, ShieldCheck, ShieldOff, Trash2 } from "lucide-react";
import { Badge, Button, Dialog, Field, IconButton, Input, Select, Table, toast } from "@/components/shell";
import { READ_ONLY_REASON, useCanChange } from "@/components/auth/session";
import { enc, type Column, type Overview } from "../api";
import { ErrorBox } from "../ui";
import { PanelCard } from "../kit";
import { delta, type DeltaDetails } from "./api";

const NAME = /^[A-Za-z_][A-Za-z0-9_]*$/;
const MAX_NAME = 128;
const MAX_EXPRESSION = 2000;
const CONSTRAINT_PREFIX = "delta.constraints.";
const NEEDS_MANAGE = "You need the Can manage permission on this table to change its columns and constraints.";

type Constraint = { name: string; expression: string };
type Dialogs =
  | { kind: "rename"; column: Column }
  | { kind: "drop"; column: Column }
  | { kind: "retype"; column: Column }
  | { kind: "nulls"; column: Column }
  | { kind: "constraint" }
  | { kind: "drop-constraint"; constraint: Constraint };

function constraintsOf(d: DeltaDetails): Constraint[] {
  return Object.entries(d.properties)
    .filter(([k]) => k.startsWith(CONSTRAINT_PREFIX))
    .map(([k, v]) => ({ name: k.slice(CONSTRAINT_PREFIX.length), expression: v }))
    .sort((a, b) => a.name.localeCompare(b.name));
}

function nameProblem(value: string, what: string): string | null {
  const v = value.trim();
  if (!v) return null;
  if (v.length > MAX_NAME) return `A ${what} name is at most ${MAX_NAME} characters.`;
  if (!NAME.test(v)) return `A ${what} name uses letters, digits and underscores and cannot start with a digit.`;
  return null;
}

/** A confirm dialog whose failure stays inside it: the backend's reason is shown above the buttons, and a second click while it runs does nothing. */
function ActionDialog({ title, description, confirmLabel, danger, ready, run, success, onClose, onDone, children }: {
  title: string; description?: ReactNode; confirmLabel: string; danger?: boolean; ready: boolean; run: () => Promise<unknown>; success: string;
  onClose: () => void; onDone: () => void; children?: ReactNode;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const running = useRef(false);
  async function submit() {
    if (running.current || !ready) return;
    running.current = true;
    setBusy(true);
    setError(null);
    try {
      await run();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
      running.current = false;
      setBusy(false);
      return;
    }
    toast.success(success);
    onDone();
  }
  return (
    <Dialog title={title} description={description} onClose={busy ? () => undefined : onClose} dismissOnBackdrop={!busy} footer={<>
      <Button onClick={onClose} disabled={busy}>Cancel</Button>
      <Button variant={danger ? "danger" : "primary"} loading={busy} disabled={!ready} onClick={() => void submit()}>{confirmLabel}</Button>
    </>}>
      <form className="flex flex-col gap-3" onSubmit={(e) => { e.preventDefault(); void submit(); }}>
        {children}
        {error && <ErrorBox message={error} />}
      </form>
    </Dialog>
  );
}

function RenameColumn({ ov, column, onClose, onDone }: { ov: Overview; column: Column; onClose: () => void; onDone: () => void }) {
  const [value, setValue] = useState(column.name);
  const next = value.trim();
  const clash = ov.columns.some((c) => c.name.toLowerCase() === next.toLowerCase() && c.name !== column.name);
  const problem = nameProblem(next, "column") ?? (clash ? `The table already has a column named ${next}.` : null);
  const ready = !!next && next !== column.name && !problem;
  return (
    <ActionDialog title={`Rename ${column.name}`} confirmLabel="Rename" ready={ready} success={`Renamed ${column.name} to ${next}`} onClose={onClose} onDone={onDone}
      description="The table is rewritten as one new version. Older versions keep the old name."
      run={() => delta(ov, `/columns/${enc(column.name)}`, { method: "PATCH", body: JSON.stringify({ new_name: next }), quiet: true })}>
      <Field label="New name" required error={problem}>
        <Input autoFocus value={value} onChange={(e) => setValue(e.target.value)} wrapperClassName="w-full" maxLength={MAX_NAME} aria-label="New column name" />
      </Field>
    </ActionDialog>
  );
}

/** The types a column can be widened to (Databricks type widening). A decimal gets a larger precision with the same scale, so it is offered as a number. */
function widerTypes(type: string): string[] {
  switch (type.trim().toUpperCase()) {
    case "TINYINT": return ["SMALLINT", "INT", "BIGINT", "DOUBLE"];
    case "SMALLINT": return ["INT", "BIGINT", "DOUBLE"];
    case "INTEGER": case "INT": return ["BIGINT", "DOUBLE"];
    case "FLOAT": case "REAL": return ["DOUBLE"];
    case "DATE": return ["TIMESTAMP_NTZ"];
    default: return [];
  }
}

function decimalOf(type: string): { precision: number; scale: number } | null {
  const m = /^DECIMAL\((\d+),\s*(\d+)\)$/i.exec(type.trim());
  return m ? { precision: Number(m[1]), scale: Number(m[2]) } : null;
}

function WidenColumn({ ov, column, onClose, onDone }: { ov: Overview; column: Column; onClose: () => void; onDone: () => void }) {
  const dec = decimalOf(column.type);
  const options = widerTypes(column.type);
  const [choice, setChoice] = useState(options[0] ?? "");
  const [precision, setPrecision] = useState(dec ? String(Math.min(dec.precision + 4, 38)) : "");
  const p = Number(precision);
  const problem = dec && precision !== "" && (!Number.isInteger(p) || p <= dec.precision || p > 38) ? `Use a whole number from ${dec.precision + 1} to 38.` : null;
  const next = dec ? `DECIMAL(${precision},${dec.scale})` : choice;
  return (
    <ActionDialog title={`Widen ${column.name}`} confirmLabel="Widen type" ready={!!next && !problem && (!dec || precision !== "")} success={`${column.name} is now ${next}`} onClose={onClose} onDone={onDone}
      description="A type can only get wider, so every value stays the same. The table is rewritten as one new version. Older versions keep the old type."
      run={() => delta(ov, `/columns/${enc(column.name)}`, { method: "PATCH", body: JSON.stringify({ type: next }), quiet: true })}>
      <p className="text-[13px] text-[var(--muted)]">Current type <span className="mono">{column.type}</span></p>
      {dec ? (
        <Field label={`New precision (scale stays ${dec.scale})`} required error={problem}>
          <Input autoFocus value={precision} inputMode="numeric" onChange={(e) => setPrecision(e.target.value)} wrapperClassName="w-full" aria-label="New decimal precision" />
        </Field>
      ) : (
        <Field label="New type" required>
          <Select value={choice} onChange={setChoice} options={options.map((o) => ({ value: o, label: o }))} aria-label="New column type" />
        </Field>
      )}
    </ActionDialog>
  );
}

function DropColumn({ ov, column, onClose, onDone }: { ov: Overview; column: Column; onClose: () => void; onDone: () => void }) {
  const [typed, setTyped] = useState("");
  return (
    <ActionDialog title={`Drop ${column.name}`} confirmLabel="Drop column" danger ready={typed === column.name} success={`Dropped column ${column.name}`} onClose={onClose} onDone={onDone}
      description="The table is rewritten without this column as one new version. Older versions still have it: read one with VERSION AS OF or restore it from the History tab."
      run={() => delta(ov, `/columns/${enc(column.name)}`, { method: "DELETE", quiet: true })}>
      <Field label={<>Type <span className="mono">{column.name}</span> to confirm</>}>
        <Input autoFocus value={typed} onChange={(e) => setTyped(e.target.value)} wrapperClassName="w-full" aria-label="Column name to confirm" autoComplete="off" />
      </Field>
    </ActionDialog>
  );
}

/** Require a value in a column (SET NOT NULL) or allow empty values again (DROP NOT NULL). Either way the table gets one new version and no data is rewritten. */
function ColumnNulls({ ov, column, onClose, onDone }: { ov: Overview; column: Column; onClose: () => void; onDone: () => void }) {
  const makeRequired = column.nullable;
  return (
    <ActionDialog title={makeRequired ? `Require a value in ${column.name}` : `Allow empty values in ${column.name}`} confirmLabel={makeRequired ? "Require a value" : "Allow empty values"} ready
      success={makeRequired ? `${column.name} now requires a value` : `${column.name} now allows empty values`} onClose={onClose} onDone={onDone}
      description={makeRequired
        ? <>Every row is checked first. If a row has no value in <span className="mono">{column.name}</span>, the change is refused and the message says how many rows. Otherwise the table gets one new version, and a later write with no value in this column fails. No data is rewritten.</>
        : <>Writes may leave <span className="mono">{column.name}</span> empty again. The table gets one new version and no data is rewritten.</>}
      run={() => delta(ov, `/columns/${enc(column.name)}`, { method: "PATCH", body: JSON.stringify({ not_null: makeRequired }), quiet: true })} />
  );
}

function AddConstraint({ ov, existing, onClose, onDone }: { ov: Overview; existing: Constraint[]; onClose: () => void; onDone: () => void }) {
  const [name, setName] = useState("");
  const [expression, setExpression] = useState("");
  const n = name.trim();
  const e = expression.trim();
  const clash = existing.some((c) => c.name.toLowerCase() === n.toLowerCase());
  const problem = nameProblem(n, "constraint") ?? (clash ? `A constraint named ${n} already exists.` : null);
  const tooLong = e.length > MAX_EXPRESSION ? `The condition is at most ${MAX_EXPRESSION} characters.` : null;
  return (
    <ActionDialog title="Add a CHECK constraint" confirmLabel="Add constraint" ready={!!n && !!e && !problem && !tooLong} success={`Added constraint ${n}`} onClose={onClose} onDone={onDone}
      description="Every row already in the table must satisfy the condition, and every later write is checked against it. A write that breaks it fails."
      run={() => delta(ov, "/constraints", { method: "POST", body: JSON.stringify({ name: n, expression: e }), quiet: true })}>
      <Field label="Name" required error={problem}>
        <Input autoFocus value={name} onChange={(ev) => setName(ev.target.value)} wrapperClassName="w-full" maxLength={MAX_NAME} aria-label="Constraint name" />
      </Field>
      <Field label="Condition" required error={tooLong} hint="A SQL condition, for example id > 0 or price >= 0 or status IN ('open', 'closed').">
        <Input className="mono" value={expression} onChange={(ev) => setExpression(ev.target.value)} wrapperClassName="w-full" aria-label="CHECK condition" />
      </Field>
    </ActionDialog>
  );
}

function DropConstraint({ ov, constraint, onClose, onDone }: { ov: Overview; constraint: Constraint; onClose: () => void; onDone: () => void }) {
  return (
    <ActionDialog title={`Drop ${constraint.name}`} confirmLabel="Drop constraint" danger ready success={`Dropped constraint ${constraint.name}`} onClose={onClose} onDone={onDone}
      description={<>Writes are no longer checked against <span className="mono">{constraint.expression}</span>. Rows already in the table are not changed.</>}
      run={() => delta(ov, `/constraints/${enc(constraint.name)}`, { method: "DELETE", quiet: true })} />
  );
}

/** Columns and CHECK constraints of a Delta table: rename, drop, require a value, add and drop constraints. Everything here needs Can manage on the table. */
export default function ColumnsPanel({ ov, details, onChanged }: { ov: Overview; details: DeltaDetails; onChanged: () => void }) {
  const canChange = useCanChange();
  const allowed = canChange && details.can_manage;
  const reason = !canChange ? READ_ONLY_REASON : NEEDS_MANAGE;
  const [dialog, setDialog] = useState<Dialogs | null>(null);
  const constraints = constraintsOf(details);
  const done = () => { setDialog(null); onChanged(); };
  const partitions = new Set(details.partition_columns.map((c) => c.toLowerCase()));

  const columnRows = [
    { key: "name", header: "Name", cell: (c: Column) => <span className="mono">{c.name}</span> },
    { key: "type", header: "Type", cell: (c: Column) => <span className="mono text-[var(--muted)]">{c.type}</span> },
    { key: "nullable", header: "Nulls", cell: (c: Column) => (c.nullable ? <span className="text-[var(--muted)]">Allowed</span> : <Badge tone="info">Required</Badge>) },
    {
      key: "actions", header: "", width: "168px", align: "right" as const, cell: (c: Column) => {
        const wider = decimalOf(c.type) ? decimalOf(c.type)!.precision < 38 : widerTypes(c.type).length > 0;
        const isPartition = partitions.has(c.name.toLowerCase());
        return (
        <span className="inline-flex gap-1">
          <IconButton size="sm" label={allowed ? `Rename ${c.name}` : reason} icon={<Pencil />} disabled={!allowed} onClick={() => setDialog({ kind: "rename", column: c })} />
          <IconButton size="sm" label={!allowed ? reason : isPartition ? `${c.name} is a partition column and its type cannot change` : !wider ? `${c.type} cannot be widened` : `Widen the type of ${c.name}`} icon={<Maximize2 />}
            disabled={!allowed || isPartition || !wider} onClick={() => setDialog({ kind: "retype", column: c })} />
          <IconButton size="sm" label={!allowed ? reason : c.nullable ? `Require a value in ${c.name}` : `Allow empty values in ${c.name}`} icon={c.nullable ? <ShieldCheck /> : <ShieldOff />}
            disabled={!allowed} onClick={() => setDialog({ kind: "nulls", column: c })} />
          <IconButton size="sm" label={!allowed ? reason : partitions.has(c.name.toLowerCase()) ? `${c.name} is a partition column and cannot be dropped` : `Drop ${c.name}`} icon={<Trash2 />}
            disabled={!allowed || partitions.has(c.name.toLowerCase())} onClick={() => setDialog({ kind: "drop", column: c })} />
        </span>
        );
      },
    },
  ];
  const constraintRows = [
    { key: "name", header: "Name", cell: (c: Constraint) => <span className="mono">{c.name}</span> },
    { key: "expression", header: "Condition", className: "whitespace-normal break-all", cell: (c: Constraint) => <span className="mono">{c.expression}</span> },
    {
      key: "actions", header: "", width: "48px", align: "right" as const, cell: (c: Constraint) => (
        <IconButton size="sm" label={allowed ? `Drop ${c.name}` : reason} icon={<Trash2 />} disabled={!allowed} onClick={() => setDialog({ kind: "drop-constraint", constraint: c })} />
      ),
    },
  ];

  return (
    <>
      <PanelCard title="Columns" description={allowed ? undefined : reason}>
        <Table columns={columnRows} rows={ov.columns} rowKey={(c) => c.name} minWidth={420}
          empty={<div className="px-3 py-6 text-center text-[var(--muted)]">This table has no columns.</div>} />
        <p className="px-3 py-2 text-[12px] text-[var(--muted)]">
          Edit a column comment on the Overview tab. A type can only get wider: nothing narrower, and no change between unrelated types.
        </p>
      </PanelCard>

      <PanelCard title="Constraints" actions={
        <Button size="sm" icon={<Plus />} disabled={!allowed} title={allowed ? undefined : reason} onClick={() => setDialog({ kind: "constraint" })}>Add constraint</Button>
      }>
        <Table columns={constraintRows} rows={constraints} rowKey={(c) => c.name} minWidth={360}
          empty={<div className="px-3 py-6 text-center text-[var(--muted)]">No constraints. Add a CHECK so a write that breaks a rule fails instead of landing in the table.</div>} />
      </PanelCard>

      {dialog?.kind === "rename" && <RenameColumn ov={ov} column={dialog.column} onClose={() => setDialog(null)} onDone={done} />}
      {dialog?.kind === "retype" && <WidenColumn ov={ov} column={dialog.column} onClose={() => setDialog(null)} onDone={done} />}
      {dialog?.kind === "drop" && <DropColumn ov={ov} column={dialog.column} onClose={() => setDialog(null)} onDone={done} />}
      {dialog?.kind === "nulls" && <ColumnNulls ov={ov} column={dialog.column} onClose={() => setDialog(null)} onDone={done} />}
      {dialog?.kind === "constraint" && <AddConstraint ov={ov} existing={constraints} onClose={() => setDialog(null)} onDone={done} />}
      {dialog?.kind === "drop-constraint" && <DropConstraint ov={ov} constraint={dialog.constraint} onClose={() => setDialog(null)} onDone={done} />}
    </>
  );
}
