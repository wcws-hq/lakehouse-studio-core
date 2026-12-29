// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { Share2 } from "lucide-react";
import { Button, EmptyState, Table, type Column } from "@/components/shell";
import { ago } from "@/components/catalog/api";
import { ErrorBox, Loading, useAsync } from "@/components/catalog/ui";
import { sharing, sharingHref, type Recipient, type Share } from "./api";
import { TokenBadge } from "./parts";

/** Catalog landing view: what this workspace offers to others over Delta Sharing. */
export default function SharedByMe() {
  const shares = useAsync(() => sharing<Share[]>("/shares"), "sharing-shares");
  const recipients = useAsync(() => sharing<Recipient[]>("/recipients"), "sharing-recipients");
  const error = shares.error ?? recipients.error;
  if (error) return <ErrorBox message={error} />;
  if (!shares.data || !recipients.data) return <Loading />;

  const shareColumns: Column<Share>[] = [
    { key: "name", header: "Share", width: "34%", cell: (s) => <Link href={sharingHref(undefined, { share: s.id })} className="text-[var(--link)] hover:underline">{s.name}</Link> },
    { key: "tables", header: "Tables", width: "14%", cell: (s) => s.tables },
    { key: "recipients", header: "Recipients", width: "16%", cell: (s) => s.recipients },
    { key: "created", header: "Created", cell: (s) => ago(s.created_at) },
  ];
  const recipientColumns: Column<Recipient>[] = [
    { key: "name", header: "Recipient", width: "34%", cell: (r) => <Link href={sharingHref("recipients", { recipient: r.id })} className="text-[var(--link)] hover:underline">{r.name}</Link> },
    { key: "token", header: "Token", width: "14%", cell: (r) => <TokenBadge token={r.token} /> },
    { key: "shares", header: "Shares", width: "16%", cell: (r) => r.shares },
    { key: "last", header: "Last request", cell: (r) => r.last_active ? ago(r.last_active) : "Never" },
  ];
  if (shares.data.length === 0 && recipients.data.length === 0) {
    return <EmptyState icon={<Share2 size={48} strokeWidth={1.5} className="text-[var(--faint)]" />} title="Nothing is shared from this workspace yet"
      description="Delta Sharing (open protocol) lets you offer Delta tables to people and systems outside this workspace, who read them with any compatible client."
      action={<Button variant="primary" href={sharingHref()}>Set up sharing</Button>} />;
  }
  return (
    <div className="flex flex-col gap-6">
      <section aria-label="Shares">
        <div className="mb-2 flex items-center"><h2 className="text-[14px] font-semibold">Shares</h2><Button className="ml-auto" variant="link" href={sharingHref()}>Manage shares</Button></div>
        <Table columns={shareColumns} rows={shares.data} rowKey={(s) => s.id} density="dense" empty={<EmptyState compact title="No shares" />} />
      </section>
      <section aria-label="Recipients">
        <div className="mb-2 flex items-center"><h2 className="text-[14px] font-semibold">Recipients</h2><Button className="ml-auto" variant="link" href={sharingHref("recipients")}>Manage recipients</Button></div>
        <Table columns={recipientColumns} rows={recipients.data} rowKey={(r) => r.id} density="dense" empty={<EmptyState compact title="No recipients" />} />
      </section>
    </div>
  );
}
