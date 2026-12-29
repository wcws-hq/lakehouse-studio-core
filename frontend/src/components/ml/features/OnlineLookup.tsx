// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { Search, Zap } from "lucide-react";
import { api } from "@/app/lib";
import { Badge, Button, toast } from "@/components/shell";
import { ButtonGroup, Card, CodeBlock, useFetch } from "../ui";
import type { Frame, ServerStatus } from "./shared";
import { KeyInputs, SourcePicker, buildEntities, joinKeys, sourceBody, sourceReady, type Source, type Store } from "./LookupInputs";
import { ResultTable } from "./ResultTable";

type Via = "sdk" | "server";
type Result = Frame & { latency_ms: number; via: Via; features: string[]; statuses: string[][] | null };

export function OnlineLookup({ store, initialRefs = [] }: { store: Store; initialRefs?: string[] }) {
  const [source, setSource] = useState<Source>({ mode: "features", service: store.services[0]?.name ?? "", refs: initialRefs });
  const [values, setValues] = useState<Record<string, string>>({});
  const [via, setVia] = useState<Via>("sdk");
  const server = useFetch<ServerStatus>("/api/features/server", 5000);
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<Result | null>(null);

  const keys = joinKeys(source, store);
  const { rows, error: keyError } = keys.length ? buildEntities(keys, values) : { rows: [], error: null };
  const serverUp = server.data?.running ?? false;
  const effectiveVia: Via = via === "server" && !serverUp ? "sdk" : via;
  const body = { ...sourceBody(source), entities: rows, via: effectiveVia };
  const ready = sourceReady(source) && keys.length > 0 && !keyError;

  async function run() {
    setBusy(true);
    try { setResult(await api<Result>("/api/features/online", { method: "POST", body: JSON.stringify(body) })); }
    catch (e) { toast.error(e); setResult(null); }
    finally { setBusy(false); }
  }

  return (
    <div className="space-y-4">
      <Card title="Request" icon={<Search />} hue="emerald">
        <div className="space-y-4">
          <SourcePicker source={source} onChange={setSource} store={store} />
          <KeyInputs keys={keys} values={values} onChange={setValues} />
          <div>
            <div className="mb-1 font-medium">Look up via</div>
            <ButtonGroup<Via> value={effectiveVia} onChange={(v) => { if (v === "sdk" || serverUp) setVia(v); }}
              options={[{ value: "sdk", label: "Python SDK" }, { value: "server", label: `Feast server (port ${server.data?.port ?? 6566})` }]} />
            {!serverUp && <div className="mt-1 text-[12px] text-[var(--muted)]">The Feast server is stopped. Start it on the Server tab to use it here.</div>}
          </div>
          {keyError && sourceReady(source) && <div className="text-[12px] text-[var(--muted)]">{keyError}</div>}
          <Button variant="primary" icon={<Zap />} onClick={run} loading={busy} disabled={!ready}>{busy ? "Looking up" : "Look up"}</Button>
          {ready && <CodeBlock maxHeight={200}>{JSON.stringify(body, null, 2)}</CodeBlock>}
        </div>
      </Card>
      {result && (
        <Card title="Result" icon={<Zap />} hue="amber" flush right={<div className="flex gap-2"><Badge tone="info">{result.latency_ms} ms</Badge><Badge>{result.via === "server" ? "Feast server" : "Python SDK"}</Badge></div>}>
          <ResultTable frame={result} statuses={result.statuses} />
        </Card>
      )}
    </div>
  );
}
