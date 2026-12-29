// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { Download, ShieldCheck, TriangleAlert } from "lucide-react";
import { API } from "@/app/lib";
import { Badge, Button, Dialog, EmptyState, Field, Input, Skeleton, Table, buttonClass, type Column } from "@/components/shell";
import { Check } from "@/components/admin/ui";
import { Notice, send, useFetch, when, whenShort } from "../shared";
import type { Certificate, ErasureStep } from "./types";

const STATUS_LABEL: Record<string, string> = { complete: "Complete", partial: "Partial" };
const STATUS_TONE: Record<string, "ok" | "warn"> = { complete: "ok", partial: "warn" };
const STEP_LABEL: Record<string, string> = { erased: "Erased", incomplete: "Incomplete", failed: "Failed", skipped: "Skipped", no_matches: "No matches" };

const total = (c: Certificate) => c.tables.reduce((n, t) => n + (t.rows_affected ?? 0), 0);

/** Mount with a key that changes when a certificate was added or purged to reload the list. */
export function CertificateList({ onOpen }: { onOpen: (id: string) => void }) {
  const q = useFetch<{ certificates: Certificate[] }>("/api/pii/erasure/certificates");
  const columns: Column<Certificate>[] = [
    { key: "id", header: "Certificate", width: "170px", cell: (c) => <span className="mono">{c.id}</span> },
    { key: "at", header: "Issued", width: "150px", cell: (c) => whenShort(c.created_at) },
    { key: "by", header: "Requested by", width: "18%", cell: (c) => <span className="truncate">{c.requested_by}</span> },
    { key: "reason", header: "Reason", className: "whitespace-normal", cell: (c) => c.reason },
    { key: "tables", header: "Tables", width: "80px", cell: (c) => c.tables.length },
    { key: "rows", header: "Rows changed", width: "120px", cell: (c) => total(c) },
    { key: "status", header: "Status", width: "130px", cell: (c) => <Badge tone={STATUS_TONE[c.status] ?? "neutral"}>{STATUS_LABEL[c.status] ?? c.status}</Badge> },
  ];
  return (
    <Table columns={columns} rows={q.data?.certificates ?? []} rowKey={(c) => c.id} loading={!q.data && !q.error} error={q.error} onRowClick={(c) => onOpen(c.id)} minWidth={900}
      empty={<EmptyState compact title="No erasure was run yet" description="A certificate is stored for every erasure, with the tables, the counts and the statements, but never the identifier." />} />
  );
}

type VerifyResult = { matches: { id: string; created_at: number }[]; checked: number; total: number };

/** Check whether an identifier matches the salted digest in a certificate. The identifier is sent in the request body only. */
export function VerifyCard() {
  const [identifier, setIdentifier] = useState("");
  const [certificate, setCertificate] = useState("");
  const [result, setResult] = useState<VerifyResult | null>(null);
  const [busy, setBusy] = useState(false);
  async function verify() {
    setBusy(true);
    try { setResult(await send<VerifyResult>("POST", "/api/pii/erasure/verify", { identifier, certificate_id: certificate.trim() || undefined })); } catch { setResult(null); } finally { setBusy(false); }
  }
  return (
    <div className="flex flex-col gap-3">
      <div className="text-[var(--muted)]">Enter an identifier to see which certificates were issued for it. The certificate keeps only a salted scrypt digest; the text is recomputed for each certificate and compared, then discarded.</div>
      <div className="flex flex-wrap items-end gap-2">
        <Field label="Identifier" className="w-[340px]"><Input value={identifier} onChange={(e) => { setIdentifier(e.target.value); setResult(null); }} autoComplete="off" spellCheck={false} wrapperClassName="w-full" /></Field>
        <Field label="Certificate (optional)" className="w-[200px]"><Input value={certificate} onChange={(e) => { setCertificate(e.target.value); setResult(null); }} autoComplete="off" spellCheck={false} wrapperClassName="w-full" /></Field>
        <Button icon={<ShieldCheck />} disabled={!identifier.trim()} loading={busy} onClick={() => void verify()}>Verify</Button>
      </div>
      {result && (result.matches.length > 0
        ? <div className="flex flex-wrap items-center gap-2"><Badge tone="ok">Matches</Badge>{result.matches.map((m) => <span key={m.id}>certificate <span className="mono">{m.id}</span> ({when(m.created_at)})</span>)}</div>
        : <div><Badge tone="neutral">No certificate matches this identifier</Badge></div>)}
      {result && result.checked < result.total && <div className="text-[12px] text-[var(--muted)]">Only the newest {result.checked} of {result.total} certificates were compared. Enter a certificate id to check an older one.</div>}
    </div>
  );
}

function StepRow({ t }: { t: ErasureStep }) {
  return (
    <li className="rounded-lg border border-[var(--line)] bg-[var(--surface-2)] p-3">
      <div className="flex flex-wrap items-center gap-2">
        <span className="mono">{t.table}</span>
        <Badge tone={t.status === "erased" ? "ok" : t.status === "no_matches" || t.status === "skipped" ? "neutral" : "err"}>{STEP_LABEL[t.status] ?? t.status}</Badge>
        <span className="text-[var(--muted)]">{t.action === "delete" ? "rows deleted" : "columns set to NULL"} in {t.columns.join(", ")}</span>
        <span className="ml-auto tabular-nums text-[var(--muted)]">{t.rows_before !== null ? `${t.rows_before} matching before, ${t.rows_after ?? "-"} after, ${t.rows_affected ?? "-"} changed` : ""}</span>
      </div>
      {t.reason && <div className="mt-1 text-[12px] text-[var(--muted)]">{t.reason}</div>}
      {t.statements.map((s) => <pre key={s} className="mt-2 overflow-auto whitespace-pre-wrap break-words rounded border border-[var(--divider)] bg-[var(--tag-bg)] p-2 font-mono text-[12px]">{s}</pre>)}
    </li>
  );
}

function PurgeSection({ cert, canErase, onDone }: { cert: Certificate; canErase: boolean; onDone: () => void }) {
  const [expire, setExpire] = useState(true);
  const [dry, setDry] = useState<{ tables: { table: string; files: number | null; log_versions: number | null; error: string }[] } | null>(null);
  const [confirm, setConfirm] = useState("");
  const [busy, setBusy] = useState(false);
  const deltaTables = cert.tables.filter((t) => t.kind === "delta" && (t.status === "erased" || t.status === "incomplete"));
  if (deltaTables.length === 0) return null;
  const path = `/api/pii/erasure/certificates/${cert.id}/purge`;

  async function dryRun() {
    setBusy(true);
    try { setDry(await send("POST", path, { dry_run: true, expire_log: expire })); } catch { setDry(null); } finally { setBusy(false); }
  }
  async function purge() {
    setBusy(true);
    try { await send("POST", path, { dry_run: false, confirm, expire_log: expire }); setDry(null); setConfirm(""); onDone(); } catch { /* api() already showed the error */ } finally { setBusy(false); }
  }
  return (
    <div className="mt-4 rounded-lg border border-[var(--accent-5-line)] bg-[var(--warn-bg)] p-3">
      <div className="flex items-center gap-2 font-semibold"><TriangleAlert size={16} className="text-[var(--warn)]" />Purge table history</div>
      <p className="mt-1 text-[var(--muted)]">
        Deleting rows in a Delta table writes a new version; the earlier versions still hold the erased rows, and time travel can read them until their files are vacuumed.
        Purging runs VACUUM with a retention of zero hours, which removes every file the current version does not use. It cannot be undone, ends time travel and restore to earlier versions, and may break a query reading the table at that moment.
        The transaction log also keeps per-file minimum and maximum values and the conditions of earlier commits, so you should expire its older entries too.
      </p>
      <div className="mt-2"><Check checked={expire} onChange={(v) => { setExpire(v); setDry(null); }}>Also expire older transaction log entries (writes a checkpoint)</Check></div>
      {cert.purges.length > 0 && <div className="mt-2 text-[12px] text-[var(--muted)]">Purged {cert.purges.length} time{cert.purges.length === 1 ? "" : "s"}, last {when(cert.purges[cert.purges.length - 1].at)}.</div>}
      <div className="mt-2 flex flex-wrap items-end gap-2">
        <Button loading={busy && !dry} disabled={!canErase} onClick={() => void dryRun()}>Dry run</Button>
        {dry && (
          <>
            <span className="text-[var(--muted)]">{dry.tables.map((t) => `${t.table}: ${t.error || `${t.files} file(s)${t.log_versions !== null ? `, ${t.log_versions} earlier version(s)` : ""} would go`}`).join("; ")}</span>
            <Field label="Type PURGE HISTORY to confirm" className="w-[220px]"><Input value={confirm} onChange={(e) => setConfirm(e.target.value)} wrapperClassName="w-full" /></Field>
            <Button variant="danger" loading={busy} disabled={confirm !== "PURGE HISTORY" || !canErase} onClick={() => void purge()}>Purge history</Button>
          </>
        )}
      </div>
    </div>
  );
}

export function CertificateDialog({ id, canErase, onClose, onChanged }: { id: string; canErase: boolean; onClose: () => void; onChanged: () => void }) {
  const q = useFetch<Certificate>(`/api/pii/erasure/certificates/${id}`);
  const c = q.data;
  return (
    <Dialog title={`Erasure certificate ${id}`} width={820} onClose={onClose}
      footer={<>
        {canErase && <a className={buttonClass("default")} href={`${API}/api/pii/erasure/certificates/${id}/download`}><Download size={16} />Download JSON</a>}
        <Button onClick={onClose}>Close</Button>
      </>}>
      {q.error ? <Notice tone="err">{q.error}</Notice> : !c ? <Skeleton className="h-[160px] w-full" /> : (
        <div>
          <div className="mb-3 grid grid-cols-[120px_1fr] gap-y-1">
            <span className="text-[var(--muted)]">Issued</span><span>{when(c.created_at)}</span>
            <span className="text-[var(--muted)]">Requested by</span><span>{c.requested_by}</span>
            <span className="text-[var(--muted)]">Reason</span><span>{c.reason}</span>
            <span className="text-[var(--muted)]">Matching</span><span>{c.case_insensitive ? "Case-insensitive, trimmed" : "Exact"}{c.tag_key ? `, columns found by tag ${c.tag_key}` : ""}</span>
            <span className="text-[var(--muted)]">Identifier</span><span>Not stored. A salted {c.algorithm} digest is kept so the identifier can be verified later.</span>
          </div>
          <ul className="flex flex-col gap-2">{c.tables.map((t) => <StepRow key={t.table} t={t} />)}</ul>
          <PurgeSection cert={c} canErase={canErase} onDone={() => { q.reload(); onChanged(); }} />
        </div>
      )}
    </Dialog>
  );
}
