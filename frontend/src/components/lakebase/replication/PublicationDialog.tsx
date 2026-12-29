// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { Plus } from "lucide-react";
import { api } from "@/app/lib";
import { Check, useFetch } from "@/components/admin/ui";
import { Button, Dialog, Field, Input, SearchInput, Select, SkeletonText, toast } from "@/components/shell";
import Notice from "@/components/compute/Notice";
import { useAction } from "../connect/useAction";
import { useInstance } from "../context";
import FetchNotice from "../FetchNotice";
import type { PublicationResult, PublishTables } from "./types";

type Mode = "tables" | "schemas" | "all_tables";
const NAME = /^[a-z_][a-z0-9_]{0,62}$/;
const OPERATIONS = ["insert", "update", "delete", "truncate"] as const;
const MODES: { value: Mode; label: string; description: string }[] = [
  { value: "tables", label: "Chosen tables", description: "Only the tables you tick." },
  { value: "schemas", label: "Every table of chosen schemas", description: "Tables added to those schemas later are included. Needs PostgreSQL 15 or newer." },
  { value: "all_tables", label: "All tables", description: "Every table of the database, including ones created later." },
];

/** Creates a publication as the administrator role. A publication sends every row and column of its tables: the row filters and column masks of the SQL editor do not apply. */
export default function PublicationDialog({ database, schemaPublications, onDone, onClose }: { database: string; schemaPublications: boolean; onDone: () => void; onClose: () => void }) {
  const lb = useInstance();
  const { busy, run } = useAction();
  const tables = useFetch<PublishTables>(`/api/lakebase/${lb.ref}/replication/tables?database=${encodeURIComponent(database)}`);
  const [name, setName] = useState("");
  const [mode, setMode] = useState<Mode>("tables");
  const [chosen, setChosen] = useState<string[]>([]);
  const [schemas, setSchemas] = useState("");
  const [ops, setOps] = useState<string[]>([...OPERATIONS]);
  const [viaRoot, setViaRoot] = useState(false);
  const [q, setQ] = useState("");

  const schemaList = schemas.split(/[\s,]+/).filter(Boolean);
  const shown = (tables.data?.tables ?? []).filter((t) => `${t.schema}.${t.name}`.toLowerCase().includes(q.trim().toLowerCase()));
  const nameBad = name !== "" && !NAME.test(name);
  const ready = NAME.test(name) && ops.length > 0 && (mode === "all_tables" || (mode === "tables" ? chosen.length > 0 : schemaList.length > 0));
  const key = (s: string, n: string) => `${s}\u0000${n}`;

  const create = () => void run("create", async () => {
    const picked = (tables.data?.tables ?? []).filter((t) => chosen.includes(key(t.schema, t.name))).map((t) => ({ schema: t.schema, name: t.name }));
    const out = await api<PublicationResult>(`/api/lakebase/${lb.ref}/replication/publications`, {
      method: "POST", body: JSON.stringify({ name, database, mode, tables: mode === "tables" ? picked : [], schemas: mode === "schemas" ? schemaList : [], publish: ops, via_root: viaRoot }),
    });
    toast.success(out.created ? `Publication ${out.name} created` : `A publication named ${out.name} already exists, nothing changed`);
    out.warnings.forEach((w) => toast.warning(w));
    onDone();
    onClose();
  });

  return (
    <Dialog title="New publication" description={`Database ${database}`} onClose={busy ? () => undefined : onClose} width={620}
      footer={<><Button onClick={onClose} disabled={busy !== null}>Cancel</Button><Button variant="primary" icon={<Plus />} loading={busy === "create"} disabled={!ready || !lb.canManage} onClick={create}>Create publication</Button></>}>
      <div className="flex flex-col gap-4">
        <Field label="Name" hint="Lower-case letters, digits and underscores." error={nameBad ? "Start with a lower-case letter or underscore. Use only lower-case letters, digits and underscores." : undefined}>
          <Input value={name} invalid={nameBad} onChange={(e) => setName(e.target.value)} autoComplete="off" spellCheck={false} placeholder="orders_out" />
        </Field>
        <Field label="What to publish">
          <Select value={mode} onChange={setMode} options={MODES.map((m) => ({ ...m, disabled: m.value === "schemas" && !schemaPublications }))} />
        </Field>
        {mode === "tables" && (
          <div className="flex flex-col gap-2">
            <FetchNotice error={tables.error} stale={false} what="the tables" onRetry={tables.reload} />
            <SearchInput value={q} onValueChange={setQ} placeholder="Search tables" />
            {!tables.data && !tables.error && <SkeletonText lines={3} />}
            {tables.data && (
              <ul className="max-h-[220px] overflow-auto rounded-lg border border-[var(--line)] bg-[var(--surface-1)] p-2">
                {shown.length === 0 && <li className="px-1 py-2 text-[var(--muted)]">No tables match.</li>}
                {shown.map((t) => (
                  <li key={key(t.schema, t.name)} className="py-0.5">
                    <Check checked={chosen.includes(key(t.schema, t.name))} onChange={(v) => setChosen((c) => (v ? [...c, key(t.schema, t.name)] : c.filter((x) => x !== key(t.schema, t.name))))}>
                      <span className="mono">{t.schema}.{t.name}</span>
                      {!t.primary_key && <span className="ml-2 text-[12px] text-[var(--warn)]">no primary key</span>}
                    </Check>
                  </li>
                ))}
              </ul>
            )}
            {tables.data?.truncated && <Notice tone="info">Only the first tables are listed. Search to narrow them, or publish a whole schema.</Notice>}
          </div>
        )}
        {mode === "schemas" && (
          <Field label="Schemas" hint="Separate with commas or spaces."><Input value={schemas} onChange={(e) => setSchemas(e.target.value)} autoComplete="off" spellCheck={false} placeholder="public, sales" /></Field>
        )}
        <div className="flex flex-col gap-1.5">
          <div className="font-medium">Changes to send</div>
          <div className="flex flex-wrap gap-x-5 gap-y-1.5">
            {OPERATIONS.map((o) => <Check key={o} checked={ops.includes(o)} onChange={(v) => setOps((c) => (v ? [...c, o] : c.filter((x) => x !== o)))}>{o}</Check>)}
          </div>
        </div>
        <Check checked={viaRoot} onChange={setViaRoot}>Send changes of a partition as changes of its parent table</Check>
        <Notice tone="warn">A publication sends every row and every column of its tables. Row filters and column masks of the SQL editor do not apply to it, and anyone who holds the replication login can read them all.</Notice>
      </div>
    </Dialog>
  );
}
