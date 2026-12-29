// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Hammer, Pencil, Trash2, Zap } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { api } from "@/app/lib";
import { ConfirmDialog, useFetch } from "@/components/admin/ui";
import { useHasPermission } from "@/components/auth/session";
import { Button, PageHeader, toast } from "@/components/shell";
import ConnectionDialog from "../ConnectionDialog";
import { providerLook } from "../providers";
import type { BootstrapRun, Connection, Host, HostTest, ProviderInfo } from "../types";
import ConnectionTestCard from "./ConnectionTestCard";
import DbtTargetsCard from "./DbtTargetsCard";
import EngineCard from "./EngineCard";
import HostKeyCard from "./HostKeyCard";
import JobsCard from "./JobsCard";
import TunnelsCard from "./TunnelsCard";
import WorkerCard from "./WorkerCard";
import { CONNECTIONS_CRUMB, Card, DetailPlaceholder, HostStateBadge, Notice } from "./shared";

/** Detail page of one custom SSH host: host keys, connection test, worker setup, engine, dbt targets, tunnels and job capabilities. */
export default function HostDetailPage({ connection, onConnectionChange }: { connection: Connection; onConnectionChange: () => void }) {
  const router = useRouter();
  const base = `/api/remote/hosts/${connection.id}`;
  const canManage = useHasPermission("engines.manage"); // the server sends the address, keys, setup log, dbt targets and tunnels of a host to people who hold it only
  const runs = useFetch<{ runs: BootstrapRun[] }>(canManage ? `${base}/bootstrap` : null, 5000);
  const bootstrapping = runs.data?.runs.some((r) => r.status === "running") ?? false;
  const host = useFetch<Host>(base, bootstrapping ? 5000 : 15000);
  const [editing, setEditing] = useState(false);
  const [removing, setRemoving] = useState(false);
  const [testing, setTesting] = useState(false);
  const [test, setTest] = useState<{ result: HostTest | null; error: string | null }>({ result: null, error: null });
  const providers = useFetch<{ providers: ProviderInfo[] }>(editing ? "/api/clouds/providers" : null);

  const h = host.data;
  const refresh = () => { host.reload(); runs.reload(); };

  async function runTest() {
    setTesting(true);
    try {
      const result = await api<HostTest>(`${base}/test`, { method: "POST", quiet: true });
      setTest({ result, error: null });
      if (result.ok) toast.success("Connection tested");
    } catch (e) {
      setTest({ result: null, error: (e as Error).message });
    } finally {
      setTesting(false);
      refresh();
    }
  }

  if (!h) return <DetailPlaceholder error={host.error} />;

  const installed = h.worker?.components ?? {};
  const hasWorker = Object.values(installed).some((c) => c?.installed);
  const look = providerLook("custom");
  const hostLine = h.address === undefined ? [] : [`${h.address}:${h.port}`, `user ${h.user}`, h.auth_method === "key" ? "SSH key" : "password"];
  const needManage = "Needs the engines.manage permission. A workspace administrator can grant it.";

  return (
    <div className="max-w-5xl space-y-5">
      <PageHeader className="mb-0" breadcrumb={[{ label: "Compute", href: "/compute" }, CONNECTIONS_CRUMB, { label: h.name }]}
        icon={look.icon} iconHue={look.hue}
        title={<span className="inline-flex max-w-full items-center gap-3"><span className="truncate">{h.name}</span><HostStateBadge state={h.state} /></span>}
        description={<>
          {hostLine.length > 0 && <span className="mono text-[13px]">{hostLine.join("  ·  ")}</span>}
          {h.bastion && <span className="mono mt-0.5 block text-[13px]">via bastion {h.bastion.user}@{h.bastion.host}:{h.bastion.port}</span>}
          {h.source && (
            <span className="mt-1 block">
              Launched from <Link href={`/compute/clouds/${h.source.connection_id}`} className="text-[var(--link)] hover:underline">{h.source.connection_name}</Link> in {h.source.region}
            </span>
          )}
        </>}
        actions={<>
          <Button icon={<Zap />} loading={testing} disabled={!canManage} title={canManage ? undefined : needManage} onClick={runTest}>{testing ? "Testing" : "Test connection"}</Button>
          <Button icon={<Pencil />} disabled={!canManage} title={canManage ? undefined : needManage} onClick={() => setEditing(true)}>Edit</Button>
          <Button variant="danger" icon={<Trash2 />} disabled={!canManage} title={canManage ? undefined : needManage} onClick={() => setRemoving(true)}>Remove host</Button>
        </>} />
      {(host.error ?? providers.error) && <Notice tone="err">{host.error ?? providers.error}</Notice>}

      {canManage ? (
        <>
          <HostKeyCard host={h} onChanged={refresh} />
          <ConnectionTestCard host={h} result={test.result} testing={testing} error={test.error} />
          <WorkerCard host={h} runs={runs.data?.runs ?? []} onChanged={refresh} />
          {installed.postgres?.installed && <EngineCard host={h} onChanged={refresh} />}
          {hasWorker
            ? <DbtTargetsCard key={h.worker?.bootstrapped_at ?? "none"} hostId={h.id} />
            : <Card title="dbt targets" icon={<Hammer />} hue="amber"><p className="text-[var(--muted)]">Set up the worker to get dbt targets for this host.</p></Card>}
          <TunnelsCard hostId={h.id} />
        </>
      ) : <Notice tone="info">{`The address, host keys, worker setup, dbt targets and tunnels of this host are shown to people with the engines.manage permission. ${needManage}`}</Notice>}
      <JobsCard host={h} />

      {editing && providers.data && (
        <ConnectionDialog providers={providers.data.providers} connection={connection} onClose={() => setEditing(false)}
          onSaved={() => { setEditing(false); onConnectionChange(); refresh(); }} />
      )}
      {removing && (
        <ConfirmDialog title="Remove host?" confirmLabel="Remove host" onClose={() => setRemoving(false)}
          onConfirm={async () => { await api(`/api/clouds/${connection.id}`, { method: "DELETE" }); toast.success(`Removed ${h.name}`); router.push("/compute/clouds"); }}
          body={<>This removes <span className="font-medium">{h.name}</span> from Lakehouse together with its pinned keys, stored credentials, worker records and engine. Nothing is uninstalled from the machine itself.</>} />
      )}
    </div>
  );
}
