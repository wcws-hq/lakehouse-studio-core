// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Database } from "lucide-react";
import Link from "next/link";
import { useState } from "react";
import { api } from "@/app/lib";
import { ConfirmDialog, fmtMs, useFetch } from "@/components/admin/ui";
import type { EngineList } from "@/components/compute/types";
import { Badge, Button, toast, type BadgeTone } from "@/components/shell";
import type { Host } from "../types";
import { Card, Row, Rows, mono, useAction } from "./shared";

const link = "text-[var(--link)] hover:underline";
const ENGINE_STATUS: Record<string, { label: string; tone: BadgeTone }> = {
  ready: { label: "Running", tone: "ok" },
  stopped: { label: "Stopped", tone: "neutral" },
  unreachable: { label: "Unreachable", tone: "err" },
  unavailable: { label: "Unavailable", tone: "err" },
};

export default function EngineCard({ host, onChanged }: { host: Host; onChanged: () => void }) {
  const engines = useFetch<EngineList>("/api/engines", 15000);
  const [confirming, setConfirming] = useState(false);
  const register = useAction();
  const registered = host.engine !== null;
  const info = host.engine ? engines.data?.engines.find((e) => e.name === host.engine) : undefined;
  const base = `/api/remote/hosts/${host.id}/engine`;
  const status = ENGINE_STATUS[host.engine_status ?? "unavailable"] ?? ENGINE_STATUS.unavailable;

  return (
    <Card title="Engine" icon={<Database />} hue="violet" actions={registered
      ? <Button variant="danger" onClick={() => setConfirming(true)}>Unregister engine</Button>
      : <Button variant="primary" loading={register.busy}
          onClick={() => void register.run(async () => { await api<Host>(base, { method: "POST" }); onChanged(); toast.success("Engine registered"); })}>
          {register.busy ? "Registering" : "Register engine"}
        </Button>}>
      <p className="text-[var(--muted)]">The PostgreSQL on this host appears as its own engine, so the SQL editor, SQL warehouses and jobs can use it through an SSH tunnel.</p>
      <Rows>
        <Row label="Engine name"><span className={mono}>{host.engine ?? `postgres:${host.name}`}</span></Row>
        <Row label="Status">{registered ? <Badge tone={status.tone} dot>{status.label}</Badge> : <span className="text-[var(--muted)]">Not registered</span>}</Row>
        {registered && <Row label="Latency">{fmtMs(info?.latency_ms)}</Row>}
        {info?.detail && <Row label="Detail">{info.detail}</Row>}
      </Rows>
      <div className="flex gap-4">
        <Link href="/engines" className={link}>Open engines</Link>
        <Link href="/sql" className={link}>Open SQL editor</Link>
      </div>
      {confirming && (
        <ConfirmDialog title="Unregister engine?" confirmLabel="Unregister" onClose={() => setConfirming(false)}
          onConfirm={async () => { await api<Host>(base, { method: "DELETE" }); onChanged(); toast.success("Engine unregistered"); }}
          body={<>The engine <span className={mono}>{host.engine}</span> is removed from this workspace and SQL warehouses or jobs that use it stop working. The PostgreSQL installation stays on the host and can be registered again.</>} />
      )}
    </Card>
  );
}
