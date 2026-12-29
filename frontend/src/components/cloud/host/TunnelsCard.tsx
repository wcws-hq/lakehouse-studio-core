// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Cable } from "lucide-react";
import { useState } from "react";
import { api } from "@/app/lib";
import { fmtTime, useFetch } from "@/components/admin/ui";
import { Badge, Button, Field, Input, Table, toast, type Column } from "@/components/shell";
import type { TunnelInfo } from "../types";
import { Card, Notice, mono, useAction } from "./shared";

export default function TunnelsCard({ hostId }: { hostId: string }) {
  const tunnels = useFetch<{ tunnels: TunnelInfo[] }>(`/api/remote/hosts/${hostId}/tunnels`, 5000);
  const [remoteHost, setRemoteHost] = useState("127.0.0.1");
  const [remotePort, setRemotePort] = useState("");
  const open = useAction();
  const close = useAction();
  const portNumber = Number(remotePort);
  const portOk = Number.isInteger(portNumber) && portNumber >= 1 && portNumber <= 65535;
  const list = tunnels.data?.tunnels ?? [];
  const base = `/api/remote/hosts/${hostId}/tunnels`;

  async function openTunnel() {
    await open.run(async () => {
      const t = await api<TunnelInfo>(base, { method: "POST", body: JSON.stringify({ remote_host: remoteHost.trim(), remote_port: portNumber }) });
      setRemotePort("");
      tunnels.reload();
      toast.success(`Opened tunnel on local port ${t.local_port}`);
    });
  }

  const columns: Column<TunnelInfo>[] = [
    { key: "local", header: "Local", cell: (t) => <span className={mono}>{t.local_host}:{t.local_port}</span> },
    { key: "remote", header: "Remote", cell: (t) => <span className={mono}>{t.remote_host}:{t.remote_port}</span> },
    { key: "purpose", header: "Purpose", width: "100px", cell: (t) => <Badge tone={t.purpose === "engine" ? "violet" : "neutral"}>{t.purpose === "engine" ? "Engine" : "Manual"}</Badge> },
    { key: "connections", header: "Connections", width: "110px", cell: (t) => t.connections },
    { key: "opened", header: "Opened", width: "180px", cell: (t) => fmtTime(t.opened_at) },
    { key: "actions", header: <span className="sr-only">Actions</span>, width: "170px", align: "right", cell: (t) => t.purpose === "manual"
      ? <Button size="sm" disabled={close.busy} aria-label={`Close tunnel to ${t.remote_host}:${t.remote_port}`}
          onClick={() => void close.run(async () => { await api(`${base}/${t.id}`, { method: "DELETE" }); tunnels.reload(); toast.success(`Closed tunnel to ${t.remote_host}:${t.remote_port}`); })}>Close</Button>
      : <span className="text-xs text-[var(--muted)]">Managed by the engine</span> },
  ];

  return (
    <Card title="Tunnels" icon={<Cable />} hue="cyan">
      <p className="text-[var(--muted)]">Tunnels forward a local port on this server to a port reachable from the host, through the SSH connection.</p>
      {tunnels.error && <Notice tone="err">{tunnels.error}</Notice>}
      {list.length === 0 ? <p className="text-[var(--muted)]">No tunnels are open.</p> : (
        <div className="rounded-lg border border-[var(--line)]">
          <Table columns={columns} rows={list} rowKey={(t) => t.id} />
        </div>
      )}
      {list.some((t) => t.purpose === "engine") && <p className="text-xs text-[var(--muted)]">Engine tunnels are opened and closed with the engine. Stop or unregister the engine to close them.</p>}

      <form className="flex flex-wrap items-end gap-3 pt-1" onSubmit={(e) => { e.preventDefault(); void openTunnel(); }}>
        <Field label="Remote host"><Input aria-label="Remote host" wrapperClassName="w-48" value={remoteHost} onChange={(e) => setRemoteHost(e.target.value)} /></Field>
        <Field label="Remote port"><Input aria-label="Remote port" wrapperClassName="w-28" inputMode="numeric" value={remotePort} onChange={(e) => setRemotePort(e.target.value)} /></Field>
        <Button type="submit" variant="primary" loading={open.busy} disabled={!portOk || remoteHost.trim() === ""}>{open.busy ? "Opening" : "Open tunnel"}</Button>
      </form>
    </Card>
  );
}
