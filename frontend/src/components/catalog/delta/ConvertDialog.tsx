// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { Button, Dialog, Field, Input, toast } from "@/components/shell";
import { api } from "@/app/lib";
import type { Overview } from "../api";
import { useSubmit } from "../ui";

type Converted = { fqn: string; version: number; replaced: boolean };

/** Write a DuckDB table, for example one built by dbt, as a Delta table: in place, or as a Delta copy under another name. */
export default function ConvertDialog({ ov, onClose, onDone }: { ov: Overview; onClose: () => void; onDone: (fqn: string, replaced: boolean) => void }) {
  const [target, setTarget] = useState(`${ov.name}_delta`);
  const inPlace = target.trim() === ov.name;
  const { busy, submit } = useSubmit(async () => {
    const r = await api<Converted>("/api/delta/convert", { method: "POST", body: JSON.stringify({ catalog: ov.catalog, schema_name: ov.schema, name: ov.name, target: target.trim() }) });
    toast.success(r.replaced ? `Converted ${ov.name} to Delta` : `Created Delta table ${r.fqn.split(".").pop()}`);
    onDone(r.fqn, r.replaced);
  });
  return (
    <Dialog title={`Convert ${ov.name} to Delta`} width={520} onClose={onClose} footer={<>
      <Button onClick={onClose}>Cancel</Button>
      <Button variant="primary" loading={busy} disabled={!target.trim()} onClick={submit}>Convert</Button>
    </>}>
      <div className="flex flex-col gap-3">
        <p>Writes the rows of <span className="mono">{ov.fqn}</span> as a Delta table, which adds table history, time travel and MERGE.</p>
        <Field label="Delta table name" hint="Keep the name to replace this table in place, or enter a new name to keep both.">
          <Input autoFocus value={target} onChange={(e) => setTarget(e.target.value)} wrapperClassName="w-full" onKeyDown={(e) => { if (e.key === "Enter" && target.trim()) void submit(); }} />
        </Field>
        {inPlace && (
          <p className="text-[var(--warn)]">
            The table is replaced by a Delta table with the same name in one transaction.
            {ov.dbt ? " dbt manages this table and will rebuild it as a plain table the next time it runs the model." : ""}
          </p>
        )}
      </div>
    </Dialog>
  );
}
