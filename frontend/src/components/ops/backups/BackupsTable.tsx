// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { ChevronDown, Download, Lock, RotateCcw, ShieldCheck, Trash2 } from "lucide-react";
import { useState } from "react";
import { API, api } from "@/app/lib";
import { ConfirmDialog, fmtBytes, fmtTime } from "@/components/admin/ui";
import { Badge, Button, EmptyState, IconButton, Menu, Spinner, Table, Tooltip, toast, type Column } from "@/components/shell";
import { RestoreInPlaceDialog, RestoreNewDialog } from "./RestoreDialogs";
import VerifyDialog from "./VerifyDialog";
import { KIND_LABEL, type Backup } from "./types";

function StatusCell({ b }: { b: Backup }) {
  if (b.status === "running") return <Badge tone="info" icon={<Spinner size={12} />}>{b.stage ?? "Running"}</Badge>;
  if (b.status === "failed") return <Tooltip label={b.error ?? "The backup failed."}><span><Badge tone="err" dot>Failed</Badge></span></Tooltip>;
  return <Badge tone="ok" dot>Finished</Badge>;
}

function Contents({ b }: { b: Backup }) {
  const c = b.contents;
  if (!c) return <span className="text-[var(--muted)]">-</span>;
  const summary = `${c.files.toLocaleString()} files, ${c.sqlite_databases} databases, ${c.warehouse ? "with" : "no"} warehouse`;
  return (
    <span className="flex items-center gap-1.5" title={c.left_out.length ? `${summary}. Left out: ${c.left_out.join(", ")}` : summary}>
      <Badge>{b.options.include_delta ? "With Delta data" : "No Delta data"}</Badge>
      {b.options.include_secrets && <Badge tone="warn">Secrets</Badge>}
    </span>
  );
}

export default function BackupsTable({ items, loading, canManage, canRestore, envSlug, envName, reload }: {
  items: Backup[]; loading: boolean; canManage: boolean; canRestore: boolean; envSlug: string; envName: string; reload: () => void;
}) {
  const [verify, setVerify] = useState<Backup | null>(null);
  const [restoreNew, setRestoreNew] = useState<Backup | null>(null);
  const [restoreHere, setRestoreHere] = useState<Backup | null>(null);
  const [remove, setRemove] = useState<Backup | null>(null);

  const columns: Column<Backup>[] = [
    { key: "status", header: "Status", width: "110px", cell: (b) => <StatusCell b={b} /> },
    { key: "created", header: "Created", width: "200px", cell: (b) => <span title={b.note || undefined}>{fmtTime(b.created_at)}</span> },
    { key: "by", header: "By", width: "95px", cell: (b) => (
      <span className="block truncate" title={`${b.created_by} (${KIND_LABEL[b.kind].toLowerCase()})`}>
        {b.created_by.split("@")[0]}
        {b.kind !== "manual" && <span className="ml-1.5 text-[12px] text-[var(--muted)]">{KIND_LABEL[b.kind].toLowerCase()}</span>}
      </span>
    ) },
    { key: "size", header: "Size", width: "100px", align: "right", cell: (b) => (
      <span className="inline-flex items-center justify-end gap-1.5">
        {b.encrypted && <Tooltip label="Encrypted with a passphrase"><span className="inline-flex text-[var(--ok)]"><Lock size={14} aria-label="Encrypted" /></span></Tooltip>}
        {b.size_bytes === null ? "-" : fmtBytes(b.size_bytes)}
      </span>
    ) },
    { key: "contents", header: "Contents", width: "170px", cell: (b) => <Contents b={b} /> },
    { key: "verified", header: "Verified", width: "90px", cell: (b) => (
      b.last_verified ? (
        <Tooltip label={`${fmtTime(b.last_verified.at)} by ${b.last_verified.by}`}>
          <span><Badge tone={b.last_verified.checksum_ok && b.last_verified.readable !== false ? "ok" : "err"}>{b.last_verified.checksum_ok && b.last_verified.readable !== false ? "Passed" : "Failed"}</Badge></span>
        </Tooltip>
      ) : <span className="text-[var(--muted)]">Not yet</span>
    ) },
    { key: "actions", className: "sticky right-0 bg-[var(--bg)] shadow-[-14px_0_12px_-8px_var(--bg)]", header: <span className="sr-only">Actions</span>, width: canManage ? "200px" : "0px", align: "right", cell: (b) => {
      if (!canManage || b.status === "running") return null;
      const ok = b.status === "ok";
      return (
        <span className="inline-flex items-center justify-end gap-1">
          {ok && <IconButton label="Verify" icon={<ShieldCheck />} size="sm" onClick={() => setVerify(b)} />}
          {ok && (
            <Tooltip label="Download">
              <a href={`${API}/api/backups/${b.id}/download`} download aria-label="Download"
                className="inline-flex size-6 items-center justify-center rounded text-[var(--muted)] hover:bg-[var(--hover)] hover:text-[var(--text)] [&_svg]:size-4"><Download /></a>
            </Tooltip>
          )}
          {ok && canRestore && (
            <Menu align="end" trigger={<Button size="sm" icon={<RotateCcw />} iconRight={<ChevronDown />}>Restore</Button>} items={[
              { label: "Restore into a new environment...", onSelect: () => setRestoreNew(b) },
              { label: "Restore in place...", danger: true, onSelect: () => setRestoreHere(b) },
            ]} />
          )}
          <IconButton label="Delete" icon={<Trash2 />} size="sm" onClick={() => setRemove(b)} />
        </span>
      );
    } },
  ];

  return (
    <>
      <Table className="[&_table]:min-w-[780px]" columns={columns} rows={items} rowKey={(b) => b.id} loading={loading}
        empty={<EmptyState compact art="folder" title="No backups yet" description="Use Back up now to take the first one, or turn on a schedule below." />} />
      {verify && <VerifyDialog backup={verify} onClose={() => setVerify(null)} onDone={reload} />}
      {restoreNew && <RestoreNewDialog backup={restoreNew} envSlug={envSlug} envName={envName} onClose={() => setRestoreNew(null)} onFinished={reload} />}
      {restoreHere && <RestoreInPlaceDialog backup={restoreHere} envSlug={envSlug} envName={envName} onClose={() => setRestoreHere(null)} onFinished={reload} />}
      {remove && (
        <ConfirmDialog title="Delete backup" confirmLabel="Delete backup" danger onClose={() => setRemove(null)}
          body={<>This permanently deletes the backup of {fmtTime(remove.created_at)}{remove.size_bytes ? ` (${fmtBytes(remove.size_bytes)})` : ""}. It cannot be restored afterwards.</>}
          onConfirm={async () => { await api(`/api/backups/${remove.id}`, { method: "DELETE" }); toast.success("Backup deleted"); reload(); }} />
      )}
    </>
  );
}
