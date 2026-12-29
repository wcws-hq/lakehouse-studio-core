// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Dialog, Spinner, Table, type Column } from "@/components/shell";
import { Notice, useFetch } from "../shared";
import { describe, type Expectation } from "./model";

type Failures = { expectation: { id: string; description: string }; sql: string; limit: number; restricted: boolean; columns: string[]; rows: unknown[][]; truncated: boolean; governed: boolean };

/** Rows that break one check right now. The server reads them as the signed-in person, so row filters and column masks apply. */
export function FailuresDialog({ suiteId, expectation, onClose }: { suiteId: string; expectation: Pick<Expectation, "id" | "type" | "column" | "params">; onClose: () => void }) {
  const res = useFetch<Failures>(`/api/quality/suites/${suiteId}/failures?expectation=${encodeURIComponent(expectation.id)}&limit=20`);
  const d = res.data;
  const columns: Column<unknown[]>[] = (d?.columns ?? []).map((name, i) => ({
    key: `${i}:${name}`, header: name, width: "160px", className: "mono",
    cell: (row) => (row[i] === null || row[i] === undefined ? <span className="text-[var(--muted)]">null</span> : <span className="truncate">{String(row[i])}</span>),
  }));
  return (
    <Dialog title="Failing rows" width={900} onClose={onClose} description={describe(expectation)}>
      {res.error ? <div role="alert" className="text-[var(--err)]">{res.error}</div>
        : !d ? <div className="flex items-center gap-2 py-6 text-[var(--muted)]"><Spinner size={16} /> Reading the table</div>
        : (
          <div className="flex flex-col gap-3">
            {(d.restricted || d.governed) && (
              <Notice>Some values are hidden or filtered by a data policy that applies to you, so these rows may differ from what an unrestricted person sees.</Notice>
            )}
            <div className="text-[12px] text-[var(--muted)]">Rows that break this check in the table now (up to {d.limit}), which can differ from the last run.</div>
            <Table columns={columns} rows={d.rows} rowKey={(_, i) => String(i)} maxHeight={360} density="dense"
              empty={<div className="py-6 text-center text-[var(--muted)]">No rows break this check right now.</div>} />
            <details className="text-[12px] text-[var(--muted)]"><summary className="cursor-pointer">Query used</summary><pre className="mono mt-1 whitespace-pre-wrap break-words">{d.sql}</pre></details>
          </div>
        )}
    </Dialog>
  );
}
