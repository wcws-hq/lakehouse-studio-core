// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { History as HistoryIcon, RefreshCw, RotateCcw } from "lucide-react";
import { Badge, Button, Dialog, EmptyState, Field, IconButton, Input, Menu, Select, Table, toast, type Column } from "@/components/shell";
import { fmtStamp, pathFor, type Overview } from "../api";
import { TableCard } from "../kit";
import { ErrorBox, Loading, useAsync, useSubmit } from "../ui";
import { delta, post, versionQuery, type DeltaVersion } from "./api";

const KEYS: [string, string][] = [
  ["num_added_rows", "rows added"], ["num_target_rows_inserted", "inserted"], ["num_target_rows_updated", "updated"], ["num_target_rows_deleted", "deleted"],
  ["num_deleted_rows", "deleted"], ["num_updated_rows", "updated"], ["num_copied_rows", "copied"], ["numFilesAdded", "files added"], ["numFilesRemoved", "files removed"],
  ["num_added_files", "files added"], ["num_removed_files", "files removed"], ["numRestoredFile", "files restored"], ["numRemovedFile", "files removed"],
];

/** The few counts that describe a commit, for example "3 rows added, 1 files added". */
function summary(m: Record<string, unknown>): string {
  const seen = new Set<string>();
  const out: string[] = [];
  for (const [k, label] of KEYS) {
    const v = m[k];
    if (typeof v === "number" && v > 0 && !seen.has(label)) { seen.add(label); out.push(`${v.toLocaleString()} ${label}`); }
    if (out.length === 3) break;
  }
  return out.join(", ");
}

function RestoreDialog({ ov, versions, initial, onClose, onDone }: { ov: Overview; versions: DeltaVersion[]; initial?: number; onClose: () => void; onDone: () => void }) {
  const latest = versions[0]?.version ?? 0;
  const [mode, setMode] = useState<"version" | "timestamp">("version");
  const [version, setVersion] = useState(String(initial ?? Math.max(0, latest - 1)));
  const [stamp, setStamp] = useState("");
  const valid = mode === "version" ? version !== "" : stamp !== "";
  const { busy, submit } = useSubmit(async () => {
    await post(ov, "/restore", mode === "version" ? { version: Number(version) } : { timestamp: new Date(stamp).toISOString() });
    toast.success(mode === "version" ? `Restored ${ov.name} to version ${version}` : `Restored ${ov.name} to ${stamp.replace("T", " ")}`);
    onDone();
  });
  return (
    <Dialog title={`Restore ${ov.name}`} description="Restoring adds a new version that matches the chosen one. Nothing is deleted, so you can undo it by restoring again." onClose={onClose}
      footer={<><Button onClick={onClose}>Cancel</Button><Button variant="primary" icon={<RotateCcw />} loading={busy} disabled={!valid} onClick={submit}>Restore</Button></>}>
      <div className="flex flex-col gap-3">
        <Field label="Restore to">
          <Select value={mode} aria-label="Restore to" className="w-full" onChange={setMode}
            options={[{ value: "version", label: "A version" }, { value: "timestamp", label: "A point in time" }]} />
        </Field>
        {mode === "version" ? (
          <Field label="Version">
            <Select value={version} aria-label="Version" className="w-full" onChange={setVersion}
              options={versions.map((v) => ({ value: String(v.version), label: `Version ${v.version}, ${v.operation}${v.timestamp ? `, ${fmtStamp(v.timestamp)}` : ""}` }))} />
          </Field>
        ) : (
          <Field label="Date and time" hint="Your local time. The latest version committed at or before this moment is restored.">
            <Input type="datetime-local" step={1} value={stamp} onChange={(e) => setStamp(e.target.value)} wrapperClassName="w-full" />
          </Field>
        )}
      </div>
    </Dialog>
  );
}

export default function DeltaHistory({ ov, onChanged }: { ov: Overview; onChanged: () => void }) {
  const router = useRouter();
  const q = useAsync(() => delta<DeltaVersion[]>(ov, "/history"), ov.fqn);
  const [open, setOpen] = useState<DeltaVersion | null>(null);
  const [restore, setRestore] = useState<{ version?: number } | null>(null);
  if (q.error) return <ErrorBox message={q.error} />;
  if (!q.data) return <Loading />;
  const rows = q.data;
  const latest = rows[0]?.version;
  const reload = () => { q.reload(); onChanged(); };

  const columns: Column<DeltaVersion>[] = [
    { key: "v", header: "Version", width: "11%", cell: (v) => <span className="flex items-center gap-2">{v.version}{v.version === latest && <Badge tone="ok">Current</Badge>}</span> },
    { key: "ts", header: "Timestamp", width: "18%", cell: (v) => (v.timestamp ? fmtStamp(v.timestamp) : "") },
    { key: "op", header: "Operation", width: "14%", cell: (v) => v.operation },
    { key: "user", header: "User", width: "14%", cell: (v) => v.user || <span className="text-[var(--muted)]">-</span> },
    { key: "sum", header: "Summary", cell: (v) => <span className="text-[var(--muted)]" title={summary(v.metrics)}>{summary(v.metrics)}</span> },
    { key: "act", header: "", width: "48px", align: "right", cell: (v) => (
      <span onClick={(e) => e.stopPropagation()}>
        <Menu align="end" trigger={<IconButton label={`Actions for version ${v.version}`} icon={<HistoryIcon />} tooltip={false} />} items={[
          { label: "View data at this version", onSelect: () => router.push(`${pathFor(ov.fqn)}&tab=sample-data&version=${v.version}`) },
          { label: "Query in SQL editor", href: `/sql?query=${encodeURIComponent(versionQuery(ov, v.version))}` },
          { label: "Restore to this version", disabled: v.version === latest, onSelect: () => setRestore({ version: v.version }) },
        ]} />
      </span>
    ) },
  ];

  return (
    <div>
      <div className="mb-3 flex flex-wrap items-center gap-2">
        <span className="text-[var(--muted)]">{rows.length} version{rows.length === 1 ? "" : "s"}. Read any of them with <span className="mono">{ov.name} VERSION AS OF n</span> or <span className="mono">{ov.name}@vn</span>.</span>
        <Button className="ml-auto" icon={<RotateCcw />} disabled={rows.length < 2} onClick={() => setRestore({})}>Restore</Button>
        <Button icon={<RefreshCw />} loading={q.loading} onClick={reload}>Refresh</Button>
      </div>
      <TableCard><Table columns={columns} rows={rows} rowKey={(v) => String(v.version)} onRowClick={setOpen}
        empty={<EmptyState art="list" title="No versions yet" />} /></TableCard>
      {open && (
        <Dialog title={`Version ${open.version}: ${open.operation}`} width={640} onClose={() => setOpen(null)} footer={<Button onClick={() => setOpen(null)}>Close</Button>}>
          <dl className="mb-3 grid grid-cols-[120px_1fr] gap-y-1">
            <dt className="text-[var(--muted)]">Committed</dt><dd>{open.timestamp ? fmtStamp(open.timestamp) : ""}</dd>
            <dt className="text-[var(--muted)]">User</dt><dd>{open.user || "-"}</dd>
            <dt className="text-[var(--muted)]">Read version</dt><dd>{open.read_version ?? "-"}</dd>
            <dt className="text-[var(--muted)]">Writer</dt><dd>{open.engine_info || "-"}</dd>
          </dl>
          <div className="mb-1 font-semibold">Parameters</div>
          <pre className="mono mb-3 max-h-[160px] overflow-auto rounded border border-[var(--divider)] p-2 text-[12px]">{JSON.stringify(open.parameters, null, 2)}</pre>
          <div className="mb-1 font-semibold">Metrics</div>
          <pre className="mono max-h-[200px] overflow-auto rounded border border-[var(--divider)] p-2 text-[12px]">{JSON.stringify(open.metrics, null, 2)}</pre>
        </Dialog>
      )}
      {restore && <RestoreDialog ov={ov} versions={rows} initial={restore.version} onClose={() => setRestore(null)} onDone={() => { setRestore(null); reload(); }} />}
    </div>
  );
}
