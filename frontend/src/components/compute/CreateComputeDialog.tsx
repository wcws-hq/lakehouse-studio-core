// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { api } from "@/app/lib";
import { Check, useFetch } from "@/components/admin/ui";
import { Button, Dialog, Field, Input, Select, Skeleton, toast } from "@/components/shell";
import type { BootstrapComponent, Host } from "@/components/cloud/types";
import Notice from "./Notice";

type SparkMode = "local" | "standalone";

const SPARK_MODES = [{ value: "local", label: "Local" }, { value: "standalone", label: "Standalone" }];
const ORDER: BootstrapComponent[] = ["duckdb", "postgres", "spark"];

/** Creates compute on a registered SSH host by installing engine components there, then opens the host page to follow the setup log. */
export default function CreateComputeDialog({ onClose }: { onClose: () => void }) {
  const router = useRouter();
  const hosts = useFetch<{ hosts: Host[] }>("/api/remote/hosts");
  const [hostId, setHostId] = useState("");
  const [wanted, setWanted] = useState<Record<BootstrapComponent, boolean>>({ duckdb: true, postgres: false, spark: false });
  const [port, setPort] = useState("5432");
  const [sparkMode, setSparkMode] = useState<SparkMode>("local");
  const [busy, setBusy] = useState(false);

  const list = hosts.data?.hosts ?? [];
  const host = list.find((h) => h.id === hostId) ?? list[0];
  const pinned = host !== undefined && host.host_key !== null && (host.bastion === null || host.bastion_host_key !== null);
  const chosen = ORDER.filter((c) => wanted[c]);
  const portNumber = Number(port);
  const portOk = Number.isInteger(portNumber) && portNumber >= 1 && portNumber <= 65535;
  const valid = pinned && chosen.length > 0 && (!wanted.postgres || portOk);

  async function create() {
    if (!host || busy) return;
    setBusy(true);
    try {
      const body = { components: chosen, postgres_port: wanted.postgres ? portNumber : undefined, spark_mode: wanted.spark ? sparkMode : undefined };
      await api<{ run_id: number }>(`/api/remote/hosts/${host.id}/bootstrap`, { method: "POST", body: JSON.stringify(body) });
      toast.success("Compute setup started", { description: host.name });
      router.push(`/compute/clouds/${host.id}`);
    } catch (e) {
      toast.error(e);
      setBusy(false);
    }
  }

  return (
    <Dialog title="Create compute" onClose={onClose} width={560} dismissOnBackdrop={false}
      description="Compute runs on a host you control. Choose a registered SSH host and the engines to install on it over SSH. Setup continues on the host page."
      footer={<><Button onClick={onClose} disabled={busy}>Cancel</Button><Button variant="primary" loading={busy} disabled={!valid} onClick={create}>Create</Button></>}>
      <div className="flex flex-col gap-4">
        {hosts.error && <Notice>{hosts.error}</Notice>}
        {!hosts.data && !hosts.error && <Skeleton className="h-8 w-full" />}
        {hosts.data && list.length === 0 ? (
          <Notice tone="info">No SSH hosts are registered yet. <Link href="/compute/clouds" className="text-[var(--link)] hover:underline">Add a connection or adopt an instance</Link> first.</Notice>
        ) : hosts.data && (
          <>
            <Field label="Host">
              <Select aria-label="Host" className="w-full" value={host?.id ?? ""} onChange={setHostId} options={list.map((h) => ({ value: h.id, label: h.name, description: h.address }))} />
            </Field>
            {host && !pinned && <Notice>The host key of {host.name} is not pinned. Pin it on the host page before installing anything.</Notice>}
            <fieldset className="flex flex-col gap-3">
              <legend className="mb-2 font-medium">Engines</legend>
              <Check checked={wanted.duckdb} onChange={(v) => setWanted({ ...wanted, duckdb: v })}>DuckDB + dbt worker</Check>
              <div className="flex flex-wrap items-center gap-4">
                <Check checked={wanted.postgres} onChange={(v) => setWanted({ ...wanted, postgres: v })}>PostgreSQL (loopback only)</Check>
                {wanted.postgres && (
                  <label className="flex items-center gap-2">
                    <span className="text-[var(--muted)]">Port</span>
                    <Input aria-label="PostgreSQL port" wrapperClassName="w-28" inputMode="numeric" value={port} onChange={(e) => setPort(e.target.value)} invalid={!portOk} />
                    {!portOk && <span className="text-[12px] text-[var(--err)]">1 to 65535</span>}
                  </label>
                )}
              </div>
              <div className="flex flex-wrap items-center gap-4">
                <Check checked={wanted.spark} onChange={(v) => setWanted({ ...wanted, spark: v })}>Spark (optional)</Check>
                {wanted.spark && (
                  <label className="flex items-center gap-2">
                    <span className="text-[var(--muted)]">Mode</span>
                    <Select aria-label="Spark mode" className="w-36" value={sparkMode} onChange={(v) => setSparkMode(v as SparkMode)} options={SPARK_MODES} />
                  </label>
                )}
              </div>
              {chosen.length === 0 && <p className="text-[12px] text-[var(--muted)]">Select at least one engine.</p>}
            </fieldset>
          </>
        )}
      </div>
    </Dialog>
  );
}
