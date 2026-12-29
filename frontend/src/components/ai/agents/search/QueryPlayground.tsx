// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState, type FormEvent } from "react";
import { Search } from "lucide-react";
import { api } from "@/app/lib";
import { Badge, Button, EmptyState, Field, Input, Select } from "@/components/shell";
import { ErrorState } from "@/components/ml/experiments/parts";
import { fmtMs } from "@/components/ai/gateway/ui";
import type { QueryMode, QueryResult, VectorIndex } from "./types";

const MODE_LABEL: Record<QueryMode, string> = { hybrid: "Hybrid", vector: "Vector", fulltext: "Full text" };

const show = (v: unknown) => (typeof v === "string" ? v : JSON.stringify(v));

export default function QueryPlayground({ index }: { index: VectorIndex }) {
  const [query, setQuery] = useState("");
  const [k, setK] = useState("5");
  const [mode, setMode] = useState<QueryMode>(index.hybrid ? "hybrid" : "vector");
  const [filter, setFilter] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<QueryResult | null>(null);

  const modes: QueryMode[] = index.hybrid ? ["hybrid", "vector", "fulltext"] : ["vector"];
  const kNum = Number(k);
  const kOk = Number.isInteger(kNum) && kNum >= 1 && kNum <= 50;
  const metaCols = index.source.metadata_columns;

  async function run(e: FormEvent) {
    e.preventDefault();
    if (busy) return;
    setBusy(true);
    setError(null);
    try {
      setResult(await api<QueryResult>(`/api/vector/indexes/${encodeURIComponent(index.name)}/query`, {
        method: "POST", quiet: true, body: JSON.stringify({ query: query.trim(), k: kNum, mode, filter: filter.trim() || undefined }),
      }));
    } catch (err) { setError((err as Error).message); setResult(null); } finally { setBusy(false); }
  }

  return (
    <div>
      <form onSubmit={run} className="space-y-3">
        <div className="flex flex-wrap items-end gap-3">
          <Field label="Query" className="min-w-[240px] flex-1">
            <Input value={query} onChange={(e) => setQuery(e.target.value)} placeholder="Ask in your own words" wrapperClassName="w-full" leading={<Search />} maxLength={4000} />
          </Field>
          <Field label="Results (k)" className="w-24">
            <Input type="number" min="1" max="50" value={k} onChange={(e) => setK(e.target.value)} wrapperClassName="w-full" invalid={!kOk} />
          </Field>
          <Field label="Mode" className="w-36">
            <Select className="w-full" value={mode} onChange={setMode} aria-label="Search mode" options={modes.map((m) => ({ value: m, label: MODE_LABEL[m] }))} />
          </Field>
          <Button type="submit" variant="primary" icon={<Search />} loading={busy} disabled={!query.trim() || !kOk}>Search</Button>
        </div>
        <Field label="Filter" hint={metaCols.length > 0 ? `Optional SQL condition on the metadata columns: ${metaCols.join(", ")}.` : "Optional SQL condition on the metadata columns."}>
          <Input value={filter} onChange={(e) => setFilter(e.target.value)} placeholder={metaCols[0] ? `${metaCols[0]} = 'value'` : "column = 'value'"} wrapperClassName="w-full" className="mono" maxLength={1000} />
        </Field>
        {!index.hybrid && <div className="text-[12px] text-[var(--muted)]">This index was created without hybrid search, so only vector queries are available.</div>}
      </form>

      <div className="mt-5">
        {error && <ErrorState compact title="The search failed" message={error} />}
        {result && (
          <>
            <div className="mb-2 text-[var(--muted)]">{result.hits.length} {result.hits.length === 1 ? "hit" : "hits"} in {fmtMs(result.elapsed_ms)} ({MODE_LABEL[result.mode as QueryMode] ?? result.mode} search)</div>
            {result.hits.length === 0 && <EmptyState compact art="search" title="No matches" description="Nothing in this index matched the query and filter." />}
            <div className="space-y-3">
              {result.hits.map((h, i) => (
                <div key={`${h.id}-${i}`} className="rounded-lg border border-[var(--line)] bg-[var(--panel)] p-3.5 shadow-[var(--shadow-card)] transition-colors hover:border-[var(--line-strong)]">
                  <div className="flex items-center gap-2">
                    <span className="tnum text-[var(--muted)]">#{i + 1}</span>
                    <Badge tone="info">Score {h.score.toFixed(3)}</Badge>
                    <span className="min-w-0 flex-1 truncate font-medium" title={h.source}>{h.source}</span>
                  </div>
                  <p className="mt-2 max-h-48 overflow-auto whitespace-pre-wrap leading-5 [overflow-wrap:anywhere]">{h.text}</p>
                  {Object.keys(h.metadata).length > 0 && (
                    <div className="mt-2 flex flex-wrap gap-1.5">
                      {Object.entries(h.metadata).map(([key, v]) => (
                        <span key={key} title={`${key}: ${show(v)}`} className="max-w-[320px] truncate rounded-md bg-[var(--tag-bg)] px-2 py-0.5 text-[12px] shadow-[inset_0_0_0_1px_var(--line)]"><span className="text-[var(--muted)]">{key}:</span> {show(v)}</span>
                      ))}
                    </div>
                  )}
                </div>
              ))}
            </div>
          </>
        )}
        {!result && !error && !busy && <EmptyState compact art="search" title="Run a query to see what the index returns" description="Hits show the matching text, its score, source and metadata, the same results an agent or MCP client gets." />}
      </div>
    </div>
  );
}
