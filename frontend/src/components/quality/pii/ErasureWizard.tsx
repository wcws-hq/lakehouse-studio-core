// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { Eraser, ListChecks, Plus, Search, UserSearch, X } from "lucide-react";
import { READ_ONLY_REASON, useHasPermission } from "@/components/auth/session";
import { Badge, Button, Dialog, Field, IconButton, Input, Select, Table, TextArea, toast, type Column } from "@/components/shell";
import { Check } from "@/components/admin/ui";
import { Card, TablePicker, api, send, useFetch } from "../shared";
import type { Certificate, PlanTable } from "./types";

type Target = { table: string; column: string };
type Action = "null" | "delete";

const ACTION_OPTIONS = [
  { value: "null" as const, label: "Set the mapped columns to NULL" },
  { value: "delete" as const, label: "Delete the matching rows" },
];

type TargetGroup = { table: string; columns: string[]; action: Action };

/** The mapping grouped per table, with the action chosen for each. */
function payload(targets: Target[], actions: Record<string, Action>): TargetGroup[] {
  const byTable: Record<string, string[]> = {};
  for (const t of targets) {
    const cols = (byTable[t.table] ??= []);
    if (!cols.includes(t.column)) cols.push(t.column);
  }
  return Object.entries(byTable).map(([table, columns]) => ({ table, columns, action: actions[table] ?? "null" }));
}

function ManualAdd({ onAdd }: { onAdd: (t: Target) => void }) {
  const [table, setTable] = useState("");
  const [column, setColumn] = useState("");
  const cols = useFetch<{ columns: { name: string; type: string }[] }>(table ? `/api/pii/columns?table=${encodeURIComponent(table)}` : null);
  return (
    <div className="flex flex-wrap items-end gap-2">
      <Field label="Add a column by hand"><TablePicker value={table} onChange={(t) => { setTable(t); setColumn(""); }} className="min-w-[260px]" /></Field>
      <Select value={column} onChange={setColumn} aria-label="Column" placeholder="Column" className="min-w-[180px]" disabled={!cols.data}
        options={(cols.data?.columns ?? []).map((c) => ({ value: c.name, label: `${c.name} (${c.type.toLowerCase()})` }))} />
      <Button icon={<Plus />} disabled={!table || !column} onClick={() => { onAdd({ table, column }); setColumn(""); }}>Add</Button>
    </div>
  );
}

function ConfirmDialog({ identifier, ci, targets, tagKey, rows, onClose, onIssued }:
  { identifier: string; ci: boolean; targets: TargetGroup[]; tagKey: string; rows: number; onClose: () => void; onIssued: (c: Certificate) => void }) {
  const [reason, setReason] = useState("");
  const [confirm, setConfirm] = useState("");
  const [busy, setBusy] = useState(false);
  async function run() {
    setBusy(true);
    try {
      const cert = await send<Certificate>("POST", "/api/pii/erasure/execute", { identifier, case_insensitive: ci, targets, confirm, reason, tag_key: tagKey || undefined });
      toast.success(cert.status === "complete" ? "Erasure complete, certificate stored" : "Erasure finished with problems, see the certificate");
      onIssued(cert);
    } catch { /* api() already showed the error */ } finally { setBusy(false); }
  }
  return (
    <Dialog title="Erase this data subject" width={560} onClose={onClose}
      description={`About ${rows} row${rows === 1 ? "" : "s"} in ${targets.length} table${targets.length === 1 ? "" : "s"} will be changed. This cannot be undone from here.`}
      footer={<><Button onClick={onClose}>Cancel</Button><Button variant="danger" icon={<Eraser />} loading={busy} disabled={confirm !== "ERASE" || reason.trim().length < 3} onClick={() => void run()}>Erase</Button></>}>
      <div className="flex flex-col gap-3">
        <Field label="Reason" required hint="Stored with the certificate and the audit log. Do not type the identifier here.">
          <TextArea value={reason} onChange={(e) => setReason(e.target.value)} rows={3} placeholder="For example: erasure request 2026-014 from the data subject" />
        </Field>
        <Field label="Type ERASE to confirm" required><Input value={confirm} onChange={(e) => setConfirm(e.target.value)} wrapperClassName="w-full" autoComplete="off" /></Field>
      </div>
    </Dialog>
  );
}

/** Forget a data subject: map the identifier to columns, preview counts, pick the action per table, then erase and certify. */
export default function ErasureWizard({ canErase, onIssued }: { canErase: boolean; onIssued: (c: Certificate) => void }) {
  const [identifier, setIdentifier] = useState("");
  const canPreview = useHasPermission("catalog.write"); // the plan and the preview are catalog writes on the server (403 otherwise); erasing needs pii.erase on top
  const [ci, setCi] = useState(true);
  const [tagKey, setTagKey] = useState("");
  const [targets, setTargets] = useState<Target[]>([]);
  const [actions, setActions] = useState<Record<string, Action>>({});
  const [rows, setRows] = useState<PlanTable[] | null>(null);
  const [busy, setBusy] = useState<"tag" | "preview" | null>(null);
  const [confirming, setConfirming] = useState(false);
  const keys = useFetch<{ keys: { key: string; columns: number }[] }>("/api/pii/erasure/tag-keys");

  const edit = () => setRows(null); // a preview belongs to the identifier, the mapping and the matching rule it was made with

  const add = (t: Target) => { setTargets((cur) => (cur.some((x) => x.table === t.table && x.column === t.column) ? cur : [...cur, t])); edit(); };
  async function loadTagTargets(key: string) {
    setTagKey(key);
    setBusy("tag");
    try {
      const r = await api<{ targets: Target[] }>(`/api/pii/erasure/targets?tag_key=${encodeURIComponent(key)}`);
      r.targets.forEach(add);
    } catch (e) { toast.error(e); } finally { setBusy(null); } // a GET raises no toast of its own
  }
  const remove = (t: Target) => { setTargets((cur) => cur.filter((x) => x !== t)); edit(); };

  async function preview() {
    setBusy("preview");
    try {
      const r = await send<{ tables: PlanTable[] }>("POST", "/api/pii/erasure/preview", { identifier, case_insensitive: ci, targets: payload(targets, actions) });
      setRows(r.tables);
    } catch { setRows(null); } finally { setBusy(null); }
  }
  async function choose(table: string, action: Action) {
    const next = { ...actions, [table]: action };
    setActions(next);
    try {
      const r = await send<{ tables: PlanTable[] }>("POST", "/api/pii/erasure/plan", { case_insensitive: ci, targets: payload(targets, next) });
      setRows((cur) => (cur ?? []).map((row) => ({ ...row, ...(r.tables.find((t) => t.table === row.table) ?? {}), matches: row.matches, by_column: row.by_column })));
    } catch { /* api() already showed the error */ }
  }

  const erasable = (rows ?? []).filter((r) => r.eligible && (r.matches ?? 0) > 0);
  const totalRows = erasable.reduce((n, r) => n + (r.matches ?? 0), 0);

  const columns: Column<PlanTable>[] = [
    { key: "t", header: "Table", width: "28%", className: "whitespace-normal", cell: (r) => <><span className="mono">{r.table}</span><div className="text-[12px] text-[var(--muted)]">{r.kind === "delta" ? "Delta table" : r.kind} · {r.columns.join(", ")}</div></> },
    { key: "m", header: "Matching rows", width: "14%", cell: (r) => (r.eligible ? <Badge tone={(r.matches ?? 0) > 0 ? "warn" : "neutral"}>{r.matches ?? 0}</Badge> : <Badge tone="err">Skipped</Badge>) },
    { key: "a", header: "Action", width: "26%", cell: (r) => (r.eligible
      ? <Select value={actions[r.table] ?? "null"} onChange={(a) => void choose(r.table, a)} options={ACTION_OPTIONS} aria-label={`Action for ${r.table}`} className="w-full" />
      : null) },
    { key: "s", header: "Statements and notes", className: "whitespace-normal", cell: (r) => (r.eligible
      ? <div className="flex flex-col gap-1">{r.statements.map((s) => <pre key={s} className="overflow-auto whitespace-pre-wrap break-words font-mono text-[12px]">{s}</pre>)}
        {r.notes.map((n) => <div key={n} className="text-[12px] text-[var(--warn)]">{n}</div>)}</div>
      : <span className="text-[var(--muted)]">{r.reason}</span>) },
  ];

  return (
    <div className="flex flex-col gap-4">
      <Card title="1. Identify the subject and the columns that hold it" icon={<UserSearch />} hue="rose"
        hint="The identifier (an email address, a customer number) is sent only in the body of each request. It is never put in a URL, a log line, the audit log or a certificate. A row matches when a mapped column holds the identifier as its whole value; text that merely contains it inside a longer value is not found.">
        <div className="flex flex-wrap items-end gap-3">
          <Field label="Identifier" required className="w-[340px]">
            <Input value={identifier} onChange={(e) => { setIdentifier(e.target.value); edit(); }} autoComplete="off" spellCheck={false} placeholder="name@example.com" wrapperClassName="w-full" />
          </Field>
          <div className="flex h-8 items-center"><Check checked={ci} onChange={(v) => { setCi(v); edit(); }}>Ignore case and surrounding spaces in text columns</Check></div>
        </div>
        <div className="mt-4 flex flex-wrap items-end gap-3">
          <Field label="Find columns by tag" hint="Every column carrying the tag, in every table.">
            <Select value={tagKey} onChange={(k) => void loadTagTargets(k)} aria-label="Tag key" placeholder="Choose a tag key" className="min-w-[260px]" disabled={busy === "tag"}
              options={(keys.data?.keys ?? []).map((k) => ({ value: k.key, label: `${k.key} (${k.columns} column${k.columns === 1 ? "" : "s"})` }))} />
          </Field>
          <ManualAdd onAdd={add} />
        </div>
        {targets.length === 0
          ? <p className="mt-3 text-[12px] text-[var(--muted)]">No columns mapped yet. Pick a tag key or add a column by hand.</p>
          : (
            <ul className="mt-3 flex flex-wrap gap-1.5">
              {targets.map((t) => (
                <li key={`${t.table}#${t.column}`} className="inline-flex items-center gap-1 rounded-md border border-[var(--accent-line)] bg-[var(--accent-bg)] py-0.5 pl-2 pr-0.5">
                  <span className="mono text-[12px]">{t.table}.{t.column}</span>
                  <IconButton label={`Remove ${t.column}`} icon={<X />} size="sm" onClick={() => remove(t)} />
                </li>
              ))}
            </ul>
          )}
        <div className="mt-3">
          <Button variant="primary" icon={<Search />} loading={busy === "preview"} disabled={!identifier.trim() || targets.length === 0 || !canPreview} title={canPreview ? undefined : READ_ONLY_REASON} onClick={() => void preview()}>Preview matches</Button>
        </div>
      </Card>

      {rows && (
        <Card title="2. Preview and plan" icon={<ListChecks />} hue="amber"
          hint="Counts only, no rows are shown. Statements show the identifier as <identifier>. Tables a data policy applies to you on are skipped, because their counts cannot be verified. Delta tables match by a salted SHA-256 of the value, because Delta writes the condition of every change into its transaction log.">
          <Table columns={columns} rows={rows} rowKey={(r) => r.table} />
          <div className="mt-3 flex flex-wrap items-center gap-3">
            <Button variant="danger" icon={<Eraser />} disabled={!canErase || erasable.length === 0} onClick={() => setConfirming(true)}>Erase {totalRows} row{totalRows === 1 ? "" : "s"}...</Button>
            {!canErase && <span className="text-[var(--muted)]">Only administrators (permission pii.erase) can run an erasure.{canPreview ? " You can still preview." : ""}</span>}
            {canErase && erasable.length === 0 && <span className="text-[var(--muted)]">Nothing to erase: no eligible table holds the identifier.</span>}
          </div>
        </Card>
      )}
      {confirming && (
        <ConfirmDialog identifier={identifier} ci={ci} targets={payload(erasable.flatMap((r) => r.columns.map((column) => ({ table: r.table, column }))), actions)} tagKey={tagKey} rows={totalRows}
          onClose={() => setConfirming(false)}
          onIssued={(c) => { setConfirming(false); setIdentifier(""); setRows(null); setTargets([]); setActions({}); onIssued(c); }} />
      )}
    </div>
  );
}
