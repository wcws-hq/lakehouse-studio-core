// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { CircleCheck, Database, ExternalLink, Play } from "lucide-react";
import Link from "next/link";
import { useState, type ReactNode } from "react";
import { api } from "@/app/lib";
import { Button, IconTile, Spinner } from "@/components/shell";
import ResultTable from "@/components/workspace/ResultTable";
import { ErrorBanner, errorMessage } from "@/components/workspace/ui";
import type { ExecResult } from "./types";

const KEYWORDS = new Set((
  "select from where group by order having limit offset join left right inner outer full cross on using as and or not in is null like between " +
  "case when then else end distinct union all with over partition rows preceding following current row filter create or replace table view schema " +
  "if exists drop describe show summarize asc desc cast date timestamp true false"
).split(" "));

const TOKEN = /(--[^\n]*)|('(?:[^']|'')*')|\b(\d+(?:\.\d+)?)\b|\b([A-Za-z_]+)\b/g;

/** Light SQL colouring from the hue tokens (learn.css, .sql-*). Anything it does not recognise stays plain text. */
function highlight(sql: string): ReactNode[] {
  const out: ReactNode[] = [];
  let last = 0;
  for (const m of sql.matchAll(TOKEN)) {
    const at = m.index ?? 0;
    if (at > last) out.push(sql.slice(last, at));
    const [text, comment, str, num, word] = m;
    const cls = comment ? "sql-comment" : str ? "sql-str" : num ? "sql-num" : word && KEYWORDS.has(word.toLowerCase()) ? "sql-kw" : null;
    out.push(cls ? <span key={at} className={cls}>{text}</span> : text);
    last = at + text.length;
  }
  if (last < sql.length) out.push(sql.slice(last));
  return out;
}

type State = { status: "idle" } | { status: "running" } | { status: "ok"; result: ExecResult } | { status: "error"; message: string };

/** A lesson SQL block with a Run button. The statement runs on the warehouse through /api/sql/execute and shows its rows inline. */
export default function RunnableSql({ sql }: { sql: string }) {
  const [state, setState] = useState<State>({ status: "idle" });

  async function run() {
    setState({ status: "running" });
    try {
      const result = await api<ExecResult>("/api/sql/execute", { method: "POST", body: JSON.stringify({ statement: sql, row_limit: 500 }), quiet: true });
      setState({ status: "ok", result });
    } catch (e) {
      setState({ status: "error", message: errorMessage(e) });
    }
  }

  return (
    <div className="mb-4 overflow-hidden rounded-xl border border-[var(--line)] bg-[var(--surface-1)] shadow-[var(--shadow-card)]">
      <div className="flex items-center gap-2 border-b border-[var(--divider)] bg-[var(--raised)] px-3 py-1.5">
        <IconTile icon={<Database />} hue="cyan" size="sm" />
        <span className="text-[12px] font-semibold uppercase leading-4 tracking-wide text-[var(--muted)]">SQL</span>
        <div className="ml-auto flex items-center gap-2">
          <Link href={`/sql?query=${encodeURIComponent(sql)}`} className="inline-flex items-center gap-1 rounded text-[var(--accent-text)] hover:underline">
            Open in SQL Editor<ExternalLink size={12} aria-hidden />
          </Link>
          <Button variant="primary" size="sm" icon={<Play />} loading={state.status === "running"} onClick={run}>
            {state.status === "running" ? "Running" : "Run"}
          </Button>
        </div>
      </div>
      <pre className="mono m-0 overflow-auto px-4 py-3 text-[12px] leading-5 text-[var(--text)]">{highlight(sql)}</pre>
      {state.status === "running" && <div className="flex items-center gap-2 border-t border-[var(--divider)] px-4 py-3 text-[var(--muted)]"><Spinner />Running</div>}
      {state.status === "error" && <div className="border-t border-[var(--divider)] p-3"><ErrorBanner message={state.message} onDismiss={() => setState({ status: "idle" })} /></div>}
      {state.status === "ok" && (
        <div className="border-t border-[var(--divider)] p-3">
          {state.result.columns.length === 0
            ? <div className="flex items-center gap-2 text-[var(--ok)]"><CircleCheck size={16} aria-hidden />Statement executed in {state.result.duration_ms} ms.</div>
            : (
              <>
                <ResultTable columns={state.result.columns.map((c) => c.name)} rows={state.result.rows} truncated={state.result.truncated} maxHeight={320} />
                <div className="mt-1.5 text-[12px] leading-4 text-[var(--muted)]">{state.result.row_count} {state.result.row_count === 1 ? "row" : "rows"} in {state.result.duration_ms} ms</div>
              </>
            )}
        </div>
      )}
    </div>
  );
}
