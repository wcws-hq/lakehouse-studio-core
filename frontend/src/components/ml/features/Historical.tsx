// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { History, Search } from "lucide-react";
import { api } from "@/app/lib";
import { Badge, Button, Field, Input, toast } from "@/components/shell";
import { Card, CodeBlock } from "../ui";
import type { Frame } from "./shared";
import { KeyInputs, SourcePicker, buildEntities, emptySource, joinKeys, sourceBody, sourceReady, type Source, type Store } from "./LookupInputs";
import { ResultTable } from "./ResultTable";

type Result = Frame & { latency_ms: number; as_of: string; features: string[] };

export function HistoricalRetrieval({ store }: { store: Store }) {
  const [source, setSource] = useState<Source>(emptySource(store));
  const [values, setValues] = useState<Record<string, string>>({});
  const [asOf, setAsOf] = useState("");
  const [sample, setSample] = useState("10");
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<Result | null>(null);

  const keys = joinKeys(source, store);
  const anyKey = keys.some((k) => (values[k.joinKey] ?? "").trim() !== "");
  const built = anyKey ? buildEntities(keys, values) : { rows: [], error: null };
  const sampleN = Number(sample);
  const sampleBad = !anyKey && !(Number.isInteger(sampleN) && sampleN >= 1 && sampleN <= 200);
  const asOfDate = asOf ? new Date(asOf) : null;
  const asOfBad = asOfDate !== null && Number.isNaN(asOfDate.getTime());
  const body = {
    ...sourceBody(source), entities: built.rows, sample: anyKey ? undefined : sampleN,
    as_of: asOfDate && !asOfBad ? asOfDate.toISOString() : null,
  };
  const ready = sourceReady(source) && !built.error && !sampleBad && !asOfBad;

  async function run() {
    setBusy(true);
    try { setResult(await api<Result>("/api/features/historical", { method: "POST", body: JSON.stringify(body) })); }
    catch (e) { toast.error(e); setResult(null); }
    finally { setBusy(false); }
  }

  return (
    <div className="space-y-4">
      <Card title="Request" icon={<History />} hue="emerald">
        <div className="space-y-4">
          <SourcePicker source={source} onChange={setSource} store={store} />
          <Field label="As of" hint="Features are joined as they were at this time. Empty means now">
            <Input type="datetime-local" value={asOf} onChange={(e) => setAsOf(e.target.value)} invalid={asOfBad} wrapperClassName="w-64" />
          </Field>
          <div>
            <div className="mb-1 font-medium">Entity keys (optional)</div>
            <KeyInputs keys={keys} values={values} onChange={setValues} />
            {built.error && <div className="mt-2 text-[12px] text-[var(--err)]">{built.error}</div>}
          </div>
          {!anyKey && (
            <Field label="Sample N keys" hint="Used when no keys are given: keys are sampled from the first view">
              <Input type="number" min={1} max={200} value={sample} onChange={(e) => setSample(e.target.value)} invalid={sampleBad} wrapperClassName="w-28" />
            </Field>
          )}
          <Button variant="primary" icon={<Search />} onClick={run} loading={busy} disabled={!ready}>{busy ? "Retrieving" : "Retrieve"}</Button>
          {ready && <CodeBlock maxHeight={200}>{JSON.stringify(body, null, 2)}</CodeBlock>}
        </div>
      </Card>
      {result && (
        <Card title="Point-in-time join result" icon={<History />} hue="amber" flush right={<div className="flex gap-2"><Badge tone="info">{result.latency_ms} ms</Badge><Badge>as of {result.as_of}</Badge></div>}>
          <ResultTable frame={result} />
        </Card>
      )}
    </div>
  );
}
