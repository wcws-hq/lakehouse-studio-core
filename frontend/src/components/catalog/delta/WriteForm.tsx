// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { Play } from "lucide-react";
import { Button, Field, Select, TextArea } from "@/components/shell";
import type { Overview } from "../api";
import { post } from "./api";
import { ResultBox, Section, useRun } from "./parts";

type Written = { version: number; previous_version: number; metrics: Record<string, unknown> };

export default function WriteForm({ ov, onChanged }: { ov: Overview; onChanged: () => void }) {
  const [query, setQuery] = useState("");
  const [mode, setMode] = useState<"append" | "overwrite">("append");
  const [evolve, setEvolve] = useState(false);
  const w = useRun<Written>();
  return (
    <Section title="Append or overwrite from a query" description="Each write is one new table version. Columns are matched by name and cast to the table types; missing columns become null.">
      <Field label="Source query" hint="Any SELECT over tables in the warehouse, for example select * from staging.orders_today">
        <TextArea value={query} onChange={(e) => setQuery(e.target.value)} rows={4} className="mono" spellCheck={false} aria-label="Source query" />
      </Field>
      <div className="flex flex-wrap items-center gap-3">
        <Select value={mode} aria-label="Write mode" className="w-[220px]" onChange={setMode}
          options={[{ value: "append", label: "Append rows" }, { value: "overwrite", label: "Overwrite all rows" }]} />
        <label className="flex items-center gap-2"><input type="checkbox" checked={evolve} onChange={(e) => setEvolve(e.target.checked)} />Add new columns from the source (schema evolution)</label>
        <Button variant="primary" icon={<Play />} className="ml-auto" loading={w.busy} disabled={!query.trim()}
          onClick={async () => { const r = await w.run(() => post<Written>(ov, "/write", { query, mode, evolve_schema: evolve })); if (r) onChanged(); }}>
          {mode === "append" ? "Append" : "Overwrite"}
        </Button>
      </div>
      {w.result && <ResultBox title={`Committed version ${w.result.version}`} metrics={w.result.metrics} />}
    </Section>
  );
}
