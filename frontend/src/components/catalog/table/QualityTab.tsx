// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Badge, EmptyState, Table, type Column } from "@/components/shell";
import { TableExpectations, type TableExpectationRow } from "../../quality/suites/TableExpectations";
import type { Suite } from "../../quality/suites/model";
import { ago, cat, enc, type Overview } from "../api";
import { TableCard } from "../kit";
import { ErrorBox, Loading, useAsync } from "../ui";
import TableAnomalyCard from "../../quality/anomalies/TableAnomalyCard";
import TableContractCard from "../../quality/contracts/TableContractCard";
import TablePiiCard from "../../quality/pii/TablePiiCard";

type Test = { id: string; name: string; test: string; column: string | null; severity: string; status: string; failures: number | null; message: string | null; execution_time: number | null; executed_at: string | null; source: string };
type Quality = {
  available: boolean; reason?: string; tests: Test[]; summary: Record<string, number>;
  expectations: TableExpectationRow[]; suites: Suite[]; restricted: boolean;
};

function status(s: string) {
  if (s === "pass" || s === "success") return <Badge tone="ok">Passed</Badge>;
  if (s === "fail") return <Badge tone="err">Failed</Badge>;
  if (s === "error") return <Badge tone="err">Error</Badge>;
  if (s === "warn") return <Badge tone="warn">Warning</Badge>;
  return <Badge>Not run</Badge>;
}

function DbtTests({ d }: { d: Quality }) {
  if (!d.available) return <EmptyState compact art="chart" title="dbt tests do not apply" description={d.reason ?? "dbt tests are not available for this table."} />;
  if (d.tests.length === 0) return <EmptyState compact art="chart" title="No dbt tests on this table" description="Add tests in the dbt project schema file and run dbt test." />;
  const ok = (d.summary.success ?? 0) + (d.summary.pass ?? 0);
  const bad = (d.summary.fail ?? 0) + (d.summary.error ?? 0);
  const columns: Column<Test>[] = [
    { key: "test", header: "Test", width: "32%", className: "whitespace-normal", cell: (t) => <><div>{t.test}</div><div className="mono truncate text-[12px] text-[var(--muted)]">{t.name}</div></> },
    { key: "column", header: "Column", width: "16%", cell: (t) => t.column ? <span className="mono">{t.column}</span> : <span className="text-[var(--muted)]">table</span> },
    { key: "severity", header: "Severity", width: "10%", cell: (t) => <span className="text-[var(--muted)]">{t.severity.toLowerCase()}</span> },
    { key: "status", header: "Status", width: "14%", className: "whitespace-normal", cell: (t) => <>{status(t.status)}{t.message && <div className="mt-1 text-[12px] text-[var(--muted)]">{t.message}</div>}</> },
    { key: "failures", header: "Failing rows", width: "12%", cell: (t) => t.failures ?? <span className="text-[var(--muted)]">-</span> },
    { key: "last", header: "Last run", cell: (t) => (t.executed_at ? ago(t.executed_at) : "Never") },
  ];
  return (
    <div>
      <div className="mb-3 flex flex-wrap gap-2">
        <Badge tone="ok">{ok} passing</Badge>
        <Badge tone={bad ? "err" : "neutral"}>{bad} failing</Badge>
        <Badge>{d.summary["not run"] ?? 0} not run</Badge>
      </div>
      <TableCard><Table columns={columns} rows={d.tests} rowKey={(t) => t.id} /></TableCard>
    </div>
  );
}

export default function QualityTab({ ov }: { ov: Overview }) {
  const q = useAsync(() => cat<Quality>(`/table/${enc(ov.catalog)}/${enc(ov.schema)}/${enc(ov.name)}/quality`), ov.fqn);
  if (q.error) return <ErrorBox message={q.error} />;
  if (!q.data) return <Loading />;
  const d = q.data;
  return (
    <div className="flex flex-col gap-8">
      <section>
        <h3 className="mb-3 text-[15px] font-semibold">Expectations</h3>
        <TableExpectations fqn={ov.fqn} suites={d.suites} expectations={d.expectations} restricted={d.restricted} reload={q.reload} />
      </section>
      <section>
        <h3 className="mb-3 text-[15px] font-semibold">dbt tests</h3>
        <DbtTests d={d} />
      </section>
      <section aria-label="Contracts, anomalies and sensitive data" className="flex flex-col gap-4">
        <TableContractCard fqn={ov.fqn} />
        <TableAnomalyCard fqn={ov.fqn} />
        <TablePiiCard fqn={ov.fqn} />
      </section>
    </div>
  );
}
