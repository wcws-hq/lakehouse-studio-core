// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { Badge, Button, Dialog, Field, Input, SearchInput, toast, cx } from "@/components/shell";
import { ErrorBox, Loading, useAsync } from "@/components/catalog/ui";
import { send, sharing, type Candidate, type SharedTableView } from "./api";

const key = (c: Candidate) => `${c.engine}:${c.catalog}.${c.schema}.${c.name}`;

/** Pick a Delta table of this workspace and choose how recipients see it. */
export default function AddTableDialog({ shareId, taken, onClose, onDone }: { shareId: string; taken: string[]; onClose: () => void; onDone: () => void }) {
  const q = useAsync(() => sharing<Candidate[]>("/tables"), "sharing-candidates");
  const [filter, setFilter] = useState("");
  const [picked, setPicked] = useState<Candidate | null>(null);
  const [schema, setSchema] = useState("");
  const [name, setName] = useState("");
  const [history, setHistory] = useState(false);
  const [busy, setBusy] = useState(false);

  const f = filter.trim().toLowerCase();
  const rows = (q.data ?? []).filter((c) => !taken.includes(`${c.catalog}.${c.schema}.${c.name}`) && (!f || `${c.catalog}.${c.schema}.${c.name}`.toLowerCase().includes(f)));

  function pick(c: Candidate) {
    setPicked(c);
    setSchema(c.schema);
    setName(c.name);
  }
  async function add() {
    if (!picked) return;
    setBusy(true);
    try {
      await send<SharedTableView>("POST", `/shares/${shareId}/tables`, { table: `${picked.catalog}.${picked.schema}.${picked.name}`, engine: picked.engine, schema_name: schema.trim(), name: name.trim(), history });
      toast.success(`Added ${schema.trim()}.${name.trim()} to the share`);
      onDone();
    } catch {
      setBusy(false);
    }
  }
  return (
    <Dialog title="Add a table" width={620} description="Recipients read the table's Delta files as they are, so a table with a row filter or column mask cannot be shared." onClose={onClose} footer={<>
      <Button onClick={onClose}>Cancel</Button>
      <Button variant="primary" loading={busy} disabled={!picked || !schema.trim() || !name.trim()} onClick={add}>Add table</Button>
    </>}>
      <div className="flex flex-col gap-3">
        <SearchInput value={filter} onValueChange={setFilter} placeholder="Filter Delta tables" wrapperClassName="w-full" />
        {q.error ? <ErrorBox message={q.error} /> : !q.data ? <Loading /> : (
          <ul aria-label="Delta tables" className="max-h-[220px] overflow-auto rounded border border-[var(--control-border)]">
            {rows.length === 0 && <li className="px-3 py-3 text-[var(--muted)]">{q.data.length === 0 ? "This workspace has no Delta tables yet. Create one from the catalog first." : "No Delta table matches, or all of them are in this share."}</li>}
            {rows.map((c) => (
              <li key={key(c)}>
                <button type="button" aria-pressed={picked !== null && key(picked) === key(c)} onClick={() => pick(c)}
                  className={cx("flex w-full items-center gap-2 px-3 py-1.5 text-left hover:bg-[var(--hover)]", picked !== null && key(picked) === key(c) && "bg-[var(--selected)]")}>
                  <span className="min-w-0 flex-1 truncate">{c.catalog}.{c.schema}.{c.name}</span>
                  {c.engine === "uc" && <Badge>Unity Catalog</Badge>}
                </button>
              </li>
            ))}
          </ul>
        )}
        {picked && (
          <>
            <div className="grid grid-cols-2 gap-3">
              <Field label="Schema recipients see" required hint="Letters, digits, underscores and hyphens."><Input value={schema} maxLength={128} onChange={(e) => setSchema(e.target.value)} wrapperClassName="w-full" /></Field>
              <Field label="Table name recipients see" required><Input value={name} maxLength={128} onChange={(e) => setName(e.target.value)} wrapperClassName="w-full" /></Field>
            </div>
            <label className="flex items-start gap-2">
              <input type="checkbox" checked={history} onChange={(e) => setHistory(e.target.checked)} className="mt-1 accent-[var(--accent)]" />
              <span>Share history<span className="block text-[12px] text-[var(--muted)]">Lets recipients read older versions, by version or timestamp, and the change data feed if the table has it on.</span></span>
            </label>
          </>
        )}
      </div>
    </Dialog>
  );
}
