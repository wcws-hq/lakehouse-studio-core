// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useState } from "react";
import { Play } from "lucide-react";
import { api } from "@/app/lib";
import { ErrorBox } from "@/components/catalog/ui";
import { Button, Dialog, Spinner } from "@/components/shell";
import PlanViewer from "./PlanViewer";
import type { ExplainResult, ExplainTarget } from "./types";

/** Plan of one statement: estimated first (nothing runs), and with "Run the query" the real row counts and timings. */
export default function ExplainDialog({ target, onClose }: { target: ExplainTarget; onClose: () => void }) {
  const [analyze, setAnalyze] = useState(false);
  const [asked, setAsked] = useState({ analyze: false, n: 0 });
  const [result, setResult] = useState<ExplainResult | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    let live = true;
    const body = { statement: target.statement, engine: target.engine, schema_name: target.schema, params: target.params ?? {}, analyze: asked.analyze };
    api<ExplainResult>("/api/explain", { method: "POST", body: JSON.stringify(body) })
      .then((data) => { if (live) { setResult(data); setError(null); } })
      .catch((e: Error) => { if (live) { setResult(null); setError(e.message); } })
      .finally(() => { if (live) setLoading(false); });
    return () => { live = false; };
  }, [target, asked]);

  function run() {
    setLoading(true);
    setAsked((a) => ({ analyze, n: a.n + 1 }));
  }

  return (
    <Dialog title="Explain query" onClose={onClose} width={1400} className="h-[76vh]" description={<span className="mono block max-w-[900px] truncate text-[12px]">{target.statement.replace(/\s+/g, " ")}</span>}
      footer={<Button onClick={onClose}>Close</Button>}>
      <div className="flex h-full min-h-0 flex-col gap-3">
        <div className="flex flex-wrap items-center gap-3">
          <label className="flex cursor-pointer items-center gap-2">
            <input type="checkbox" className="size-4 accent-[var(--accent)]" checked={analyze} onChange={(e) => setAnalyze(e.target.checked)} />
            Run the query (EXPLAIN ANALYZE)
          </label>
          <Button variant="primary" size="sm" icon={<Play />} loading={loading} disabled={loading} onClick={run}>{analyze ? "Run and explain" : "Explain"}</Button>
          <span className="text-[12px] text-[var(--muted)]">{analyze ? "This executes the statement (read-only) to measure real row counts and timings." : "Nothing is executed: this is the engine's estimated plan."}</span>
        </div>
        {error && <ErrorBox key={error} message={error} />}
        {loading && !result && <div className="flex items-center justify-center gap-2 py-16 text-[var(--muted)]"><Spinner size={18} />Planning...</div>}
        {result && <div className={loading ? "min-h-0 flex-1 opacity-60" : "min-h-0 flex-1"}><PlanViewer key={`${result.analyze}|${result.plan.root.id}|${result.total_ms}`} result={result} /></div>}
      </div>
    </Dialog>
  );
}
