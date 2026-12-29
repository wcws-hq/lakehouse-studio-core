// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useRef, useState } from "react";
import { Pencil, Plus, Trash2, X } from "lucide-react";
import { Badge, Button, EmptyState, IconButton, Select, Table, toast, type Column } from "@/components/shell";
import { ago, pathFor } from "@/components/catalog/api";
import { ErrorBox, Loading, useAsync } from "@/components/catalog/ui";
import AddTableDialog from "./AddTableDialog";
import { send, sharing, sharingHref, type Recipient, type ShareDetailData, type ShareRecipient, type SharedTableView } from "./api";
import { ShareDialog } from "./ShareDialogs";

function GrantRow({ shareId, granted, onDone }: { shareId: string; granted: string[]; onDone: () => void }) {
  const q = useAsync(() => sharing<Recipient[]>("/recipients"), "sharing-recipients");
  const [pick, setPick] = useState<string | null>(null);
  const running = useRef(false);
  const options = (q.data ?? []).filter((r) => !granted.includes(r.id)).map((r) => ({ value: r.id, label: r.name }));
  if (q.error) return <ErrorBox message={q.error} />;
  async function grant() {
    if (!pick || running.current) return; // a second click while the request is out must not send it again
    running.current = true;
    try {
      await send("PUT", `/shares/${shareId}/recipients/${pick}`);
      toast.success("Access granted");
      setPick(null);
      onDone();
    } catch {
      /* the API helper showed the failure */
    } finally {
      running.current = false;
    }
  }
  if (q.data && q.data.length === 0) {
    return <div className="text-[var(--muted)]">There are no recipients yet. <Link href={sharingHref("recipients")} className="text-[var(--link)] hover:underline">Create one</Link> to give access to this share.</div>;
  }
  return (
    <div className="flex items-center gap-2">
      <Select aria-label="Recipient" value={pick} onChange={setPick} options={options} placeholder={options.length ? "Choose a recipient" : "Every recipient has access"} disabled={options.length === 0} className="w-[260px]" />
      <Button icon={<Plus />} disabled={!pick} onClick={grant}>Grant access</Button>
    </div>
  );
}

export default function ShareDetail({ id }: { id: string }) {
  const router = useRouter();
  const q = useAsync(() => sharing<ShareDetailData>(`/shares/${id}`), `sharing-share:${id}`);
  const [adding, setAdding] = useState(false);
  const [editing, setEditing] = useState(false);
  const running = useRef(false);
  if (q.error) return <ErrorBox message={q.error} />;
  if (!q.data) return <Loading />;
  const { share, tables, recipients } = q.data;

  async function run(action: () => Promise<unknown>, done: string) {
    if (running.current) return; // a double click on a row action sends one request
    running.current = true;
    try {
      await action();
      toast.success(done);
      q.reload();
    } catch {
      /* the API helper showed the failure */
    } finally {
      running.current = false;
    }
  }
  async function deleteShare() {
    if (!window.confirm(`Delete the share ${share.name}? Its ${recipients.length} recipient${recipients.length === 1 ? "" : "s"} lose access to it at once. The tables themselves are not touched.`)) return;
    try {
      await send("DELETE", `/shares/${id}`);
      toast.success(`Deleted share ${share.name}`);
      router.push(sharingHref());
    } catch {
      /* the API helper showed the failure */
    }
  }

  const tableColumns: Column<SharedTableView>[] = [
    { key: "as", header: "Shared as", width: "17%", cell: (t) => <span title={`${share.name}.${t.shared_as}`}>{t.shared_as}</span> },
    { key: "src", header: "Source table", width: "23%", cell: (t) => t.engine === "duckdb" ? <Link href={pathFor(t.source)} className="text-[var(--link)] hover:underline">{t.source}</Link> : <span>{t.source} <Badge>Unity Catalog</Badge></span> },
    { key: "ver", header: "Version", width: "8%", cell: (t) => t.available ? t.version : "" },
    { key: "part", header: "Partitioned by", width: "13%", cell: (t) => t.partition_columns.join(", ") },
    {
      key: "hist", header: "History", width: "14%", cell: (t) => (
        <button type="button" aria-label={`${t.history ? "Stop sharing" : "Share"} history of ${t.shared_as}`} className="cursor-pointer" onClick={() => void run(() => send("PATCH", `/shares/${id}/tables/${t.id}`, { history: !t.history }), t.history ? "History is no longer shared" : "History is shared")}>
          <Badge tone={t.history ? "info" : "neutral"}>{t.history ? "Shared" : "Latest only"}</Badge>
        </button>
      ),
    },
    { key: "cdf", header: "Change feed", width: "11%", cell: (t) => t.available ? (t.change_data_feed ? "On" : "Off") : "" },
    {
      key: "state", header: "Status", width: "12%", cell: (t) => t.available
        ? <Badge tone="ok" dot>Serving</Badge>
        : <span title={t.error ?? ""}><Badge tone="err" dot>Unavailable</Badge></span>,
    },
    { key: "rm", header: "", width: "48px", align: "right", cell: (t) => <IconButton label={`Remove ${t.shared_as}`} icon={<Trash2 />} onClick={() => void run(() => send("DELETE", `/shares/${id}/tables/${t.id}`), `Removed ${t.shared_as}`)} /> },
  ];
  const recipientColumns: Column<ShareRecipient>[] = [
    { key: "name", header: "Recipient", width: "30%", cell: (r) => <Link href={sharingHref("recipients", { recipient: r.id })} className="text-[var(--link)] hover:underline">{r.name}</Link> },
    { key: "at", header: "Granted", width: "30%", cell: (r) => <span title={r.granted_at}>{ago(r.granted_at)}</span> },
    { key: "by", header: "Granted by", cell: (r) => r.granted_by },
    { key: "rm", header: "", width: "48px", align: "right", cell: (r) => <IconButton label={`Revoke access of ${r.name}`} icon={<X />} onClick={() => void run(() => send("DELETE", `/shares/${id}/recipients/${r.id}`), `${r.name} no longer has access`)} /> },
  ];

  return (
    <div className="flex flex-col gap-8">
      <div>
        <div className="mb-1 text-[13px]"><Link href={sharingHref()} className="text-[var(--link)] hover:underline">Shares</Link><span className="px-2 text-[var(--muted)]">/</span></div>
        <div className="flex items-center gap-3">
          <h2 className="text-[18px] font-semibold leading-6">{share.name}</h2>
          <Button className="ml-auto" icon={<Pencil />} onClick={() => setEditing(true)}>Edit</Button>
          <Button variant="danger" icon={<Trash2 />} onClick={deleteShare}>Delete share</Button>
        </div>
        {share.comment && <p className="mt-1 text-[var(--muted)]">{share.comment}</p>}
        <p className="mt-1 text-[12px] text-[var(--muted)]">Created {ago(share.created_at)} by {share.created_by}. Recipients address its tables as <code>{share.name}.schema.table</code>.</p>
      </div>
      <section aria-label="Tables">
        <div className="mb-3 flex items-center">
          <h3 className="text-[14px] font-semibold">Tables</h3>
          <Button className="ml-auto" variant="primary" icon={<Plus />} onClick={() => setAdding(true)}>Add table</Button>
        </div>
        <Table columns={tableColumns} rows={tables} rowKey={(t) => t.id}
          empty={<EmptyState compact title="No tables in this share" description="Add a Delta table of this workspace to offer it to recipients." />} />
      </section>
      <section aria-label="Recipients with access">
        <h3 className="mb-3 text-[14px] font-semibold">Recipients with access</h3>
        <Table columns={recipientColumns} rows={recipients} rowKey={(r) => r.id} empty={<EmptyState compact title="No recipient can read this share yet" />} />
        <div className="mt-3"><GrantRow shareId={id} granted={recipients.map((r) => r.id)} onDone={q.reload} /></div>
      </section>
      {adding && <AddTableDialog shareId={id} taken={tables.map((t) => t.source)} onClose={() => setAdding(false)} onDone={() => { setAdding(false); q.reload(); }} />}
      {editing && <ShareDialog share={share} onClose={() => setEditing(false)} onDone={() => { setEditing(false); q.reload(); }} />}
    </div>
  );
}
