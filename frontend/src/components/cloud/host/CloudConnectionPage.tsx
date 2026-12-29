// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { KeyRound, Pencil, RefreshCw, Server, ShieldCheck, Trash2 } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { api } from "@/app/lib";
import { ConfirmDialog, fmtTime, useFetch } from "@/components/admin/ui";
import { Button, PageHeader, Skeleton, toast } from "@/components/shell";
import ConnectionDialog from "../ConnectionDialog";
import { providerLook } from "../providers";
import type { Connection, Host, ProviderInfo } from "../types";
import { CONNECTIONS_CRUMB, Card, ConnectionStatusBadge, Notice, Row, Rows, useAction } from "./shared";

const link = "text-[var(--link)] hover:underline";

/** Detail page of one cloud account or VPS provider connection (custom SSH hosts use HostDetailPage). */
export default function CloudConnectionPage({ connection, onChanged }: { connection: Connection; onChanged: () => void }) {
  const router = useRouter();
  const providers = useFetch<{ providers: ProviderInfo[] }>("/api/clouds/providers");
  const hosts = useFetch<{ hosts: Host[] }>("/api/remote/hosts");
  const [editing, setEditing] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const [warnings, setWarnings] = useState<string[]>([]);
  const validate = useAction();

  const info = providers.data?.providers.find((p) => p.id === connection.provider);
  const launched = hosts.data?.hosts.filter((h) => h.source?.connection_id === connection.id) ?? [];
  const c = connection;
  const look = providerLook(c.provider);

  async function revalidate() {
    await validate.run(async () => {
      const r = await api<Connection & { warnings?: string[] }>(`/api/clouds/${c.id}/validate`, { method: "POST" });
      setWarnings(r.warnings ?? []);
      onChanged();
      if (r.status === "valid") toast.success(`Checked ${c.name}`); else toast.warning(`Checked ${c.name}: ${r.status_detail ?? r.status}`);
    });
  }

  return (
    <div className="max-w-5xl space-y-5">
      <PageHeader className="mb-0" breadcrumb={[{ label: "Compute", href: "/compute" }, CONNECTIONS_CRUMB, { label: c.name }]}
        icon={look.icon} iconHue={look.hue}
        title={<span className="inline-flex max-w-full items-center gap-3"><span className="truncate">{c.name}</span><ConnectionStatusBadge status={c.status} /></span>}
        description={`${c.label} · ${c.service}`}
        actions={<>
          <Button icon={<RefreshCw />} loading={validate.busy} onClick={revalidate}>{validate.busy ? "Validating" : "Re-validate"}</Button>
          <Button icon={<Pencil />} onClick={() => setEditing(true)} disabled={!providers.data}>Edit</Button>
          <Button variant="danger" icon={<Trash2 />} onClick={() => setDeleting(true)}>Delete</Button>
        </>} />
      {providers.error && <Notice tone="err">{providers.error}</Notice>}
      {warnings.length > 0 && <Notice tone="warn" title="Warnings"><ul className="list-disc pl-5">{warnings.map((w) => <li key={w}>{w}</li>)}</ul></Notice>}

      <Card title="Connection" icon={<KeyRound />} hue="blue" actions={info?.supports_instances ? <Link href={`/compute/instances?connection=${c.id}`} className={link}>View instances</Link> : undefined}>
        <Rows>
          <Row label="Identity">{c.identity ?? "-"}</Row>
          <Row label="Validated">{fmtTime(c.validated_at)}</Row>
          <Row label="Status detail">{c.status_detail ?? "-"}</Row>
          <Row label="Created">{fmtTime(c.created_at)} by {c.created_by}</Row>
          {c.source && <Row label="Launched from"><Link href={`/compute/clouds/${c.source.connection_id}`} className={link}>{c.source.connection_name}</Link> in {c.source.region}</Row>}
        </Rows>
      </Card>

      {info && info.permissions.length > 0 && (
        <Card title="Permissions needed" icon={<ShieldCheck />} hue="emerald">
          <p className="text-[var(--muted)]">The credentials of this connection need these permissions to list and manage instances.</p>
          <ul className="grid grid-cols-1 gap-x-6 gap-y-1.5 md:grid-cols-2">{info.permissions.map((p) => <li key={p} className="mono truncate rounded-md bg-[var(--surface-2)] px-2 py-1 text-[12.5px]" title={p}>{p}</li>)}</ul>
          <a href={info.docs} target="_blank" rel="noopener noreferrer" className={link}>{info.label} documentation</a>
        </Card>
      )}

      <Card title="Hosts launched from this connection" icon={<Server />} hue="violet">
        {hosts.error && <p className="text-[var(--err)]">{hosts.error}</p>}
        {!hosts.error && !hosts.data && <div role="status" aria-label="Loading" className="space-y-2"><Skeleton className="h-3 w-1/2" /><Skeleton className="h-3 w-1/3" /></div>}
        {hosts.data && launched.length === 0 && <p className="text-[var(--muted)]">No hosts were launched from this connection.</p>}
        {launched.length > 0 && (
          <ul className="space-y-1.5">
            {launched.map((h) => (
              <li key={h.id}><Link href={`/compute/clouds/${h.id}`} className={link}>{h.name}</Link> <span className="text-[var(--muted)]">{h.address ?? ""}{h.source ? ` in ${h.source.region}` : ""}</span></li>
            ))}
          </ul>
        )}
      </Card>

      {editing && providers.data && (
        <ConnectionDialog providers={providers.data.providers} connection={c} onClose={() => setEditing(false)}
          onSaved={() => { setEditing(false); onChanged(); }} />
      )}
      {deleting && (
        <ConfirmDialog title="Delete connection?" confirmLabel="Delete" onClose={() => setDeleting(false)}
          onConfirm={async () => { await api(`/api/clouds/${c.id}`, { method: "DELETE" }); toast.success(`Deleted ${c.name}`); router.push("/compute/clouds"); }}
          body={<>This deletes <span className="font-medium">{c.name}</span> and its stored credentials from Lakehouse. Instances running in the account are not touched, and hosts already registered from them stay registered.</>} />
      )}
    </div>
  );
}
