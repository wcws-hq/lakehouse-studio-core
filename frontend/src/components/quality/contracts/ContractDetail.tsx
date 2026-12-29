// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { useState } from "react";
import { Archive, ArrowLeft, CheckCheck, GitPullRequestArrow, ListChecks, Pencil, Table2, Trash2 } from "lucide-react";
import { pathFor } from "@/components/catalog/api";
import { READ_ONLY_REASON, useHasPermission } from "@/components/auth/session";
import { Badge, Button, Dialog, EmptyState, Table, Tabs, toast, type Column } from "@/components/shell";
import { Card, StatusBadge, send, when } from "../shared";
import CiPanel from "./CiPanel";
import ComparePanel from "./ComparePanel";
import ConsumersPanel from "./ConsumersPanel";
import ContractEditor from "./ContractEditor";
import HistoryPanel from "./HistoryPanel";
import { STATUS_TONE, toDraft, type Contract, type ContractColumn, type Expectation, type Report } from "./types";

const TABS = [
  { value: "compare", label: "Compare" },
  { value: "schema", label: "Schema" },
  { value: "expectations", label: "Expectations" },
  { value: "history", label: "History" },
  { value: "consumers", label: "Consumers" },
  { value: "ci", label: "CI check" },
];

const SCHEMA_COLUMNS: Column<ContractColumn>[] = [
  { key: "name", header: "Column", width: "220px", cell: (c) => <span className="mono">{c.name}</span> },
  { key: "type", header: "Type", width: "200px", cell: (c) => <span className="mono">{c.type}</span> },
  { key: "nullable", header: "Nullable", width: "100px", cell: (c) => (c.nullable ? "Yes" : <Badge>NOT NULL</Badge>) },
  { key: "pii", header: "PII", width: "80px", cell: (c) => (c.pii ? <Badge tone="warn">PII</Badge> : <span className="text-[var(--muted)]">-</span>) },
  { key: "description", header: "Description", cell: (c) => c.description || <span className="text-[var(--muted)]">-</span> },
];

function params(e: Expectation): string {
  const p = e.params;
  if (e.type === "in_set") return `one of ${(p.values as unknown[] | undefined)?.join(", ") ?? ""}`;
  if (e.type === "regex") return `matches ${String(p.pattern)}`;
  if (e.type === "custom_sql") return String(p.sql ?? "");
  if (e.type === "freshness") return `at most ${String(p.max_age_hours)} h old`;
  const parts = [p.min !== undefined && `min ${p.min}${p.strict_min ? " (excluded)" : ""}`, p.max !== undefined && `max ${p.max}${p.strict_max ? " (excluded)" : ""}`].filter(Boolean);
  return parts.join(", ");
}

const EXPECTATION_COLUMNS: Column<Expectation>[] = [
  { key: "type", header: "Check", width: "200px", cell: (e) => e.type },
  { key: "column", header: "Column", width: "180px", cell: (e) => (e.column ? <span className="mono">{e.column}</span> : <span className="text-[var(--muted)]">table</span>) },
  { key: "params", header: "Condition", className: "whitespace-normal", cell: (e) => <span className="mono">{params(e) || "-"}</span> },
  { key: "severity", header: "Severity", width: "100px", cell: (e) => <Badge tone={e.severity === "error" ? "err" : "warn"}>{e.severity}</Badge> },
  { key: "mostly", header: "Pass rate", width: "100px", cell: (e) => (e.mostly === null ? "100%" : `${Math.round(e.mostly * 10000) / 100}%`) },
];

export default function ContractDetail({ contract, onChanged, onClose, onDeleted }: { contract: Contract; onChanged: () => void; onClose: () => void; onDeleted: () => void }) {
  const [tab, setTab] = useState("compare");
  const canWrite = useHasPermission("catalog.write"); // checking, editing, deprecating and deleting a contract need it; the server answers 403 otherwise
  const [editing, setEditing] = useState(false);
  const [dialog, setDialog] = useState<"delete" | "deprecate" | null>(null);
  const [busy, setBusy] = useState(false);
  const [live, setLive] = useState<Report | null>(null);
  const report = live ?? contract.last_check?.report ?? null;

  async function checkNow() {
    setBusy(true);
    try {
      const r = await send<Report>("POST", `/api/contracts/${contract.id}/check`);
      setLive(r);
      setTab("compare");
      onChanged();
    } catch { /* api() has already shown the failure */
    } finally {
      setBusy(false);
    }
  }
  async function remove() {
    setBusy(true);
    try {
      await send("DELETE", `/api/contracts/${contract.id}`);
      toast.success("Contract deleted");
      onDeleted();
    } catch { /* api() has already shown the failure */
      setBusy(false);
    }
  }
  async function deprecate() {
    setBusy(true);
    try {
      await send("PUT", `/api/contracts/${contract.id}`, { ...toDraft(contract), status: "deprecated", change_note: "Deprecated" });
      toast.success("Contract deprecated");
      setDialog(null);
      onChanged();
    } catch { /* api() has already shown the failure */
    } finally {
      setBusy(false);
    }
  }

  if (editing) {
    return <ContractEditor initial={toDraft(contract)} existing={contract} onCancel={() => setEditing(false)} onSaved={() => { setEditing(false); setLive(null); onChanged(); toast.success("Contract saved"); }} />;
  }
  return (
    <div className="flex flex-col gap-4">
      <div>
        <Button variant="ghost" size="sm" icon={<ArrowLeft />} onClick={onClose} className="-ml-2">All contracts</Button>
        <div className="mt-2 flex flex-wrap items-start gap-x-4 gap-y-3">
          <div className="min-w-0 flex-1 basis-[420px]">
            <div className="flex flex-wrap items-center gap-2">
              <Link href={pathFor(contract.table)} className="mono min-w-0 break-all text-[18px] font-semibold leading-7 hover:text-[var(--link)] hover:underline">{contract.table}</Link>
              <Badge tone="violet">v{contract.version}</Badge>
              <Badge tone={STATUS_TONE[contract.status]} dot>{contract.status}</Badge>
              {contract.last_status ? <StatusBadge status={contract.last_status} /> : <Badge>Not checked</Badge>}
            </div>
            <div className="mt-1 text-[var(--muted)]">
              Owner: {contract.owner || "not set"}. Last checked {when(contract.last_checked_at)}.
              {contract.schedule
                ? contract.status === "active" ? ` Checks run on schedule ${contract.schedule} (${contract.timezone}), next ${when(contract.next_check_at)}.` : ` The schedule ${contract.schedule} (${contract.timezone}) applies only while the contract is active.`
                : " No scheduled checks."}
              {contract.freshness_sla ? ` Freshness: ${contract.freshness_sla.column} at most ${contract.freshness_sla.max_age_hours} h old.` : ""}
            </div>
            {contract.description && <p className="mt-1.5 break-words">{contract.description}</p>}
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <Button variant="primary" icon={<CheckCheck />} loading={busy} disabled={!canWrite} title={canWrite ? undefined : READ_ONLY_REASON} onClick={() => void checkNow()}>Check now</Button>
            <Button icon={<Pencil />} disabled={!canWrite} title={canWrite ? undefined : READ_ONLY_REASON} onClick={() => setEditing(true)}>Edit</Button>
            {contract.status !== "deprecated" && <Button icon={<Archive />} disabled={!canWrite} title={canWrite ? undefined : READ_ONLY_REASON} onClick={() => setDialog("deprecate")}>Deprecate</Button>}
            <Button variant="danger" icon={<Trash2 />} disabled={!canWrite} title={canWrite ? undefined : READ_ONLY_REASON} onClick={() => setDialog("delete")}>Delete</Button>
          </div>
        </div>
      </div>
      <Tabs tabs={TABS} value={tab} onChange={setTab} />
      {tab === "compare" && (report ? <ComparePanel report={report} />
        : <Card><EmptyState compact art="search" title="This contract has not been checked yet" description="Compare the table with the contract to see drift, stale data and failed expectations."
            action={<Button variant="primary" loading={busy} disabled={!canWrite} title={canWrite ? undefined : READ_ONLY_REASON} onClick={() => void checkNow()}>Check now</Button>} /></Card>)}
      {tab === "schema" && (
        <Card title="Promised schema" hint="Columns the table promises to its readers, in order." icon={<Table2 />} hue="blue" flush>
          <Table columns={SCHEMA_COLUMNS} rows={contract.schema} rowKey={(c) => c.name} />
          <p className="px-4 py-3 text-[12px] text-[var(--muted)]">
            {contract.allow_additional_columns ? "Additional columns are allowed." : "A column that is not listed is reported as drift."}{" "}
            Widening type changes (a wider integer, BIGINT for INTEGER, a longer VARCHAR, a DECIMAL with more room, FLOAT to DOUBLE, DATE to TIMESTAMP) count as drift; removing a column, narrowing a type or changing nullability is breaking.
            Naive timestamps are read as UTC for the freshness check.
          </p>
        </Card>
      )}
      {tab === "expectations" && (
        <Card title="Expectations" hint="Checks on the data, evaluated with every contract check." icon={<ListChecks />} hue="emerald" flush>
          <Table columns={EXPECTATION_COLUMNS} rows={contract.expectations} rowKey={(e) => e.id} empty={<div className="py-6 text-center text-[var(--muted)]">This contract has no expectations. Edit it to add checks on the data.</div>} />
        </Card>
      )}
      {tab === "history" && <HistoryPanel key={`${contract.version}:${contract.last_checked_at}`} id={contract.id} />}
      {tab === "consumers" && <ConsumersPanel contract={contract} onChanged={onChanged} />}
      {tab === "ci" && <Card title="CI check" icon={<GitPullRequestArrow />} hue="violet"><CiPanel tables={[contract.table]} /></Card>}
      {dialog === "delete" && (
        <Dialog title="Delete contract" onClose={() => setDialog(null)} description={`Deletes the contract of ${contract.table} with its version and check history. The table is not touched.`}
          footer={<><Button onClick={() => setDialog(null)}>Cancel</Button><Button variant="danger" loading={busy} onClick={() => void remove()}>Delete contract</Button></>}>
          <div className="text-[var(--muted)]">Readers and pipelines that use the CI check will no longer see this table.</div>
        </Dialog>
      )}
      {dialog === "deprecate" && (
        <Dialog title="Deprecate contract" onClose={() => setDialog(null)} description="A deprecated contract is no longer checked on schedule or by the CI check. Its history stays."
          footer={<><Button onClick={() => setDialog(null)}>Cancel</Button><Button variant="primary" loading={busy} onClick={() => void deprecate()}>Deprecate</Button></>}>
          <div className="text-[var(--muted)]">This creates a new version of the contract.</div>
        </Dialog>
      )}
    </div>
  );
}
