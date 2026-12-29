// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useState } from "react";
import { KeyRound, Plus, Trash2, Variable } from "lucide-react";
import { api } from "@/app/lib";
import { Check, ErrorBanner } from "@/components/admin/ui";
import { Button, EmptyState, IconButton, IconTile, Input, Skeleton, Table, type Column } from "@/components/shell";
import type { Env } from "@/components/env/types";
import { Panel } from "./Panel";
import { SaveBar } from "./SaveBar";
import { useSave } from "./useSave";

type Row = { id: number; key: string; value: string; secret: boolean; wasSecret: boolean; hasValue: boolean; touched: boolean };
type Stored = { key: string; value: string; secret: boolean; has_value: boolean };

let nextId = 1;
const fromStored = (v: Stored): Row => ({ id: nextId++, key: v.key, value: v.value, secret: v.secret, wasSecret: v.secret, hasValue: v.has_value, touched: false });
const blank = (): Row => ({ id: nextId++, key: "", value: "", secret: false, wasSecret: false, hasValue: false, touched: true });

function problem(rows: Row[]): string | null {
  const keys = rows.map((r) => r.key.trim());
  if (keys.some((k) => k === "")) return "Every variable needs a name.";
  const dup = keys.find((k, i) => keys.indexOf(k) !== i);
  if (dup) return `The variable ${dup} appears more than once.`;
  const lost = rows.find((r) => r.wasSecret && !r.secret && !r.touched);
  if (lost) return `Enter a value for ${lost.key} before making it visible: stored secrets cannot be read back.`;
  return null;
}

function payload(rows: Row[]) {
  return rows.map((r) => ({ key: r.key.trim(), secret: r.secret, value: r.secret && r.hasValue && !r.touched ? null : r.value }));
}

function VariableTable({ rows, onChange }: { rows: Row[]; onChange: (rows: Row[]) => void }) {
  const update = (id: number, patch: Partial<Row>) => onChange(rows.map((r) => (r.id === id ? { ...r, ...patch } : r)));
  const columns: Column<Row>[] = [
    { key: "name", header: "Name", width: "30%", className: "overflow-visible!", cell: (r) => <Input aria-label="Variable name" wrapperClassName="w-full" className="mono" value={r.key} onChange={(e) => update(r.id, { key: e.target.value })} /> },
    {
      key: "value", header: "Value", className: "overflow-visible!",
      cell: (r) => {
        const stored = r.secret && r.hasValue && !r.touched;
        return (
          <Input aria-label={`Value of ${r.key || "variable"}`} wrapperClassName="w-full" className="mono" type={r.secret ? "password" : "text"} autoComplete="off"
            leading={r.secret ? <KeyRound /> : undefined} value={stored ? "" : r.value} placeholder={stored ? "Stored, hidden. Type to replace." : ""}
            onChange={(e) => update(r.id, { value: e.target.value, touched: true })} />
        );
      },
    },
    { key: "secret", header: "Secret", width: "110px", cell: (r) => <Check checked={r.secret} onChange={(v) => update(r.id, { secret: v })}>Secret</Check> },
    {
      key: "remove", header: <span className="sr-only">Remove</span>, width: "60px", align: "right",
      cell: (r) => <IconButton label={`Remove ${r.key || "variable"}`} icon={<Trash2 />} onClick={() => onChange(rows.filter((x) => x.id !== r.id))} className="hover:text-[var(--err)]" />,
    },
  ];
  return <Table columns={columns} rows={rows} rowKey={(r) => String(r.id)} />;
}

/** Key/value variables of the environment. Secrets are write-only: the API never returns their values. */
export function VariablesSection({ env }: { env: Env }) {
  const [rows, setRows] = useState<Row[] | null>(null);
  const [original, setOriginal] = useState("");
  const [loadError, setLoadError] = useState<string | null>(null);
  const [version, setVersion] = useState(0);
  const save = useSave();

  useEffect(() => {
    let live = true;
    api<{ items: Stored[] }>(`/api/environments/${env.slug}/variables`)
      .then((r) => { if (!live) return; const loaded = r.items.map(fromStored); setRows(loaded); setOriginal(JSON.stringify(payload(loaded))); setLoadError(null); })
      .catch((e: Error) => { if (live) setLoadError(e.message); });
    return () => { live = false; };
  }, [env.slug, version]);

  if (loadError) return <ErrorBanner>{loadError}</ErrorBanner>;
  if (!rows) return <div role="status" aria-label="Loading" className="flex max-w-[900px] flex-col gap-3">{[0, 1, 2].map((i) => <Skeleton key={i} className="h-10 w-full" />)}</div>;

  const invalid = problem(rows);
  const dirty = JSON.stringify(payload(rows)) !== original;

  return (
    <div className="max-w-[900px]">
      <Panel title="Variables" icon={<Variable />} hue="cyan" bodyClassName="px-0! py-0"
        description="Available to jobs, notebooks and dbt runs of this environment only. Secret values are stored hidden and cannot be viewed again."
        action={<Button icon={<Plus />} onClick={() => setRows([...rows, blank()])}>Add variable</Button>}>
        {rows.length === 0
          ? <EmptyState compact icon={<IconTile icon={<Variable />} hue="cyan" size="lg" glow />} title="No variables yet" description="Add a variable to pass a setting or a secret to the runs of this environment." />
          : <VariableTable rows={rows} onChange={setRows} />}
      </Panel>
      {dirty && invalid && <p role="alert" className="mt-3 text-[13px] text-[var(--err)]">{invalid}</p>}
      <SaveBar dirty={dirty} valid={!invalid} busy={save.busy} onReset={() => setVersion((v) => v + 1)}
        onSave={() => void save.run(async () => {
          await api(`/api/environments/${env.slug}/variables`, { method: "PUT", body: JSON.stringify({ items: payload(rows) }) });
          setVersion((v) => v + 1);
        }, "Variables saved")} />
    </div>
  );
}
