// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useRouter, useSearchParams } from "next/navigation";
import { useState } from "react";
import { MoreHorizontal, Plus } from "lucide-react";
import { Button, EmptyState, IconButton, Menu, Table, toast, type Column } from "@/components/shell";
import { ago } from "@/components/catalog/api";
import { ErrorBox, Loading, useAsync } from "@/components/catalog/ui";
import { send, sharing, sharingHref, type Issued, type Recipient } from "./api";
import { canReissue, expiryText, Mono, TokenBadge } from "./parts";
import RecipientDetail from "./RecipientDetail";
import { ActivationDialog, RecipientDialog, ReissueDialog, RotateDialog } from "./RecipientDialogs";
import TestDialog from "./TestDialog";

export default function RecipientsPanel() {
  const router = useRouter();
  const detailId = useSearchParams().get("recipient");
  const q = useAsync(() => sharing<Recipient[]>("/recipients"), "sharing-recipients");
  const [dialog, setDialog] = useState<{ kind: "create" } | { kind: "edit" | "test" | "rotate" | "reissue"; recipient: Recipient } | null>(null);
  const [issued, setIssued] = useState<Issued | null>(null);
  if (q.error) return <div className="flex flex-col items-start gap-3"><ErrorBox message={q.error} /><Button onClick={q.reload}>Retry</Button></div>;
  if (!q.data) return <Loading />;

  async function issue(r: Recipient) {
    try {
      setIssued(await send<Issued>("POST", `/recipients/${r.id}/token`, {}));
      q.reload();
    } catch {
      /* the API helper showed the failure */
    }
  }
  function rotate(r: Recipient) {
    if (r.token.status === "active") setDialog({ kind: "rotate", recipient: r }); // the dialog asks how long the current token keeps working
    else void issue(r);
  }
  async function revoke(r: Recipient) {
    if (!window.confirm(`Revoke the token of ${r.name}? Requests with it, and file links it was used to list, are refused from now on.${canReissue(r.token) ? " Its activation link stops working too." : ""}`)) return;
    try {
      await send("DELETE", `/recipients/${r.id}/token`);
      toast.success(`Revoked the token of ${r.name}`);
      q.reload();
    } catch {
      /* the API helper showed the failure */
    }
  }
  async function remove(r: Recipient) {
    if (!window.confirm(`Delete the recipient ${r.name}? Its token stops working and it loses access to ${r.shares} share${r.shares === 1 ? "" : "s"}.`)) return;
    try {
      await send("DELETE", `/recipients/${r.id}`);
      toast.success(`Deleted ${r.name}`);
      q.reload();
    } catch {
      /* the API helper showed the failure */
    }
  }

  const columns: Column<Recipient>[] = [
    { key: "name", header: "Name", width: "13%", cell: (r) => <button type="button" className="cursor-pointer text-[var(--link)] hover:underline" onClick={() => router.push(sharingHref("recipients", { recipient: r.id }))}>{r.name}</button> },
    { key: "token", header: "Token", width: "150px", cell: (r) => <TokenBadge token={r.token} /> },
    { key: "exp", header: "Expires", width: "21%", cell: (r) => expiryText(r.token) },
    { key: "ip", header: "Allowed IPs", width: "17%", cell: (r) => r.ip_allow.length ? <span className="truncate" title={r.ip_allow.join(", ")}><Mono>{r.ip_allow.join(", ")}</Mono></span> : <span className="text-[var(--muted)]">Any</span> },
    { key: "shares", header: "Shares", width: "7%", cell: (r) => r.shares },
    { key: "last", header: "Last request", width: "13%", cell: (r) => r.last_active ? <span title={r.last_active}>{ago(r.last_active)}</span> : <span className="text-[var(--muted)]">Never</span> },
    { key: "comment", header: "Comment", cell: (r) => <span className="truncate text-[var(--muted)]">{r.comment}</span> },
    {
      key: "menu", header: "", width: "48px", align: "right", cell: (r) => (
        <Menu align="end" trigger={<IconButton label={`Actions for ${r.name}`} icon={<MoreHorizontal />} />} items={[
          { label: "Test access", onSelect: () => setDialog({ kind: "test", recipient: r }) },
          { label: "View activity", href: sharingHref("activity", { recipient: r.name }) },
          { label: "Edit", onSelect: () => setDialog({ kind: "edit", recipient: r }) },
          { type: "separator" },
          { label: r.token.status === "none" ? "Issue token" : "Rotate token", onSelect: () => void rotate(r) },
          { label: "Re-issue activation link", disabled: !canReissue(r.token), description: canReissue(r.token) ? undefined : "Only while the link is not opened", onSelect: () => setDialog({ kind: "reissue", recipient: r }) },
          { label: "Revoke token", disabled: r.token.status !== "active", onSelect: () => void revoke(r) },
          { type: "separator" },
          { label: "Delete recipient", danger: true, onSelect: () => void remove(r) },
        ]} />
      ),
    },
  ];
  return (
    <div>
      <div className="mb-3 flex items-center">
        <span className="text-[var(--muted)]">{q.data.length} recipient{q.data.length === 1 ? "" : "s"}</span>
        <Button className="ml-auto" variant="primary" icon={<Plus />} onClick={() => setDialog({ kind: "create" })}>Create recipient</Button>
      </div>
      <Table columns={columns} rows={q.data} rowKey={(r) => r.id}
        empty={<EmptyState title="No recipients yet" description="A recipient reads your shares with a bearer token. Create one and send it the activation link: opening the link downloads its credential file, once."
          action={<Button variant="primary" icon={<Plus />} onClick={() => setDialog({ kind: "create" })}>Create recipient</Button>} />} />
      {dialog?.kind === "create" && <RecipientDialog onClose={() => setDialog(null)} onCreated={(i) => { setDialog(null); setIssued(i); q.reload(); }} />}
      {dialog?.kind === "edit" && <RecipientDialog recipient={dialog.recipient} onClose={() => setDialog(null)} onSaved={() => { setDialog(null); q.reload(); }} />}
      {dialog?.kind === "test" && <TestDialog recipient={dialog.recipient} onClose={() => { setDialog(null); q.reload(); }} />}
      {dialog?.kind === "rotate" && <RotateDialog recipient={dialog.recipient} onClose={() => setDialog(null)} onIssued={(i) => { setDialog(null); setIssued(i); q.reload(); }} />}
      {dialog?.kind === "reissue" && <ReissueDialog recipient={dialog.recipient} onClose={() => setDialog(null)} onIssued={(i) => { setDialog(null); setIssued(i); q.reload(); }} />}
      {issued && <ActivationDialog issued={issued} onClose={() => setIssued(null)} />}
      {detailId && <RecipientDetail id={detailId} onClose={() => router.push(sharingHref("recipients"))} onIssued={(i) => { router.push(sharingHref("recipients")); setIssued(i); q.reload(); }} />}
    </div>
  );
}
