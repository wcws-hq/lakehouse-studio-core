// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { Columns3, Rss } from "lucide-react";
import { Button, Field, Input, Select, toast } from "@/components/shell";
import { delta, post, type DeltaRows } from "./api";
import type { Overview } from "../api";
import { Section, useRun } from "./parts";

const TYPES = ["string", "long", "integer", "short", "double", "float", "boolean", "date", "timestamp", "timestamp_ntz", "binary", "decimal(18,2)"];

function Grid({ data }: { data: DeltaRows }) {
  return (
    <div>
      <div className="mb-1 text-[var(--muted)]">{data.total.toLocaleString()} change row{data.total === 1 ? "" : "s"}{data.rows.length < data.total ? `, showing the first ${data.rows.length}` : ""}</div>
      <div className="max-h-[320px] overflow-auto rounded-lg border border-[var(--divider)]">
        <table className="w-full border-collapse text-[13px]">
          <thead className="sticky top-0 bg-[var(--bg)]"><tr>{data.columns.map((c) => <th key={c} className="h-[37px] whitespace-nowrap border-b border-[var(--divider)] px-2 text-left font-bold">{c}</th>)}</tr></thead>
          <tbody>
            {data.rows.map((r, i) => (
              <tr key={i} className="hover:bg-[var(--hover)]">{r.map((v, j) => <td key={j} className="max-w-[260px] truncate whitespace-nowrap border-b border-[var(--divider)] px-2 py-1">{v === null ? <span className="italic text-[var(--muted)]">null</span> : String(v)}</td>)}</tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}

export default function SchemaPanel({ ov, cdf, feedSince, canManage, onChanged }: { ov: Overview; cdf: boolean; feedSince: number | null; canManage: boolean; onChanged: () => void }) {
  const [name, setName] = useState("");
  const [type, setType] = useState("string");
  const [from, setFrom] = useState<string | null>(null);
  const start = from ?? String(feedSince ?? 0);
  const add = useRun<{ version: number }>();
  const toggle = useRun<{ properties: Record<string, string> }>();
  const feed = useRun<DeltaRows>();

  return (
    <>
      <Section title="Schema evolution" description="Add a nullable column as a new table version. Older versions keep their original schema and read the new column as missing.">
        <div className="flex flex-wrap items-end gap-3">
          <Field label="Column name" className="w-[220px]"><Input value={name} onChange={(e) => setName(e.target.value)} wrapperClassName="w-full" aria-label="New column name" /></Field>
          <Field label="Type"><Select value={type} aria-label="New column type" className="w-[180px]" onChange={setType} options={TYPES.map((t) => ({ value: t, label: t }))} /></Field>
          <Button icon={<Columns3 />} loading={add.busy} disabled={!name.trim() || !canManage} title={canManage ? undefined : "You need the Can manage permission on this table to add a column."} className="mb-[2px]"
            onClick={async () => { const r = await add.run(() => post<{ version: number }>(ov, "/columns", { name: name.trim(), type })); if (r) { toast.success(`Added column ${name.trim()}`); setName(""); onChanged(); } }}>Add column</Button>
        </div>
      </Section>

      <Section title="Change data feed" description="When on, every write records which rows were inserted, updated or deleted, so you can read the changes between versions. It records changes made after it is turned on.">
        <div className="flex flex-wrap items-center gap-3">
          <Button icon={<Rss />} loading={toggle.busy}
            onClick={async () => {
              const r = await toggle.run(() => delta<{ properties: Record<string, string> }>(ov, "/properties", { method: "PUT", body: JSON.stringify({ properties: { "delta.enableChangeDataFeed": cdf ? "false" : "true" } }) }));
              if (r) { toast.success(`Change data feed turned ${cdf ? "off" : "on"}`); onChanged(); }
            }}>{cdf ? "Turn off" : "Turn on"}</Button>
          <span className="text-[var(--muted)]">Currently {cdf ? "on" : "off"}.</span>
          {cdf && <>
            <Field className="ml-auto w-[160px]"><Input type="number" min={0} value={start} onChange={(e) => setFrom(e.target.value)} aria-label="Read changes from version" leading={<span className="text-[12px]">from v</span>} wrapperClassName="w-full" /></Field>
            <Button loading={feed.busy} onClick={() => void feed.run(() => delta<DeltaRows>(ov, `/changes?start=${Number(start) || 0}`))}>Read changes</Button>
          </>}
        </div>
        {feed.result && <Grid data={feed.result} />}
      </Section>
    </>
  );
}
