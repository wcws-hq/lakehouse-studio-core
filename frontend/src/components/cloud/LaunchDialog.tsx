// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Rocket, Wifi } from "lucide-react";
import { useMemo, useState } from "react";
import { api } from "@/app/lib";
import { Check } from "@/components/admin/ui";
import { Button, cx, Dialog, Field, Input, SearchInput, Select, Skeleton, TextArea, toast } from "@/components/shell";
import ConnectionFileLoader from "./ConnectionFileLoader";
import { Notice } from "./host/shared";
import { configuredPlace, formatPrice, regionLabel, useCatalog, type Catalog, type RegionList } from "./InstancesData";
import { NAME_HINT, nameProblem } from "./naming";
import type { CloudImage, CloudInstance, Connection, Estimate, LaunchBody, MachineType, ProviderInfo } from "./types";

export type LaunchResult = { instance: CloudInstance; host_id: string | null };

const SHOWN_TYPES = 100;

/** Returns the parsed ports, or the first invalid entry. */
function parsePorts(text: string): { ports: number[]; invalid: string | null } {
  const ports: number[] = [];
  for (const raw of text.split(",").map((s) => s.trim()).filter(Boolean)) {
    const n = Number(raw);
    if (!/^\d+$/.test(raw) || n < 1 || n > 65535) return { ports, invalid: raw };
    ports.push(n);
  }
  return { ports, invalid: null };
}

function TypePicker({ types, selected, onSelect, loading, error }: { types: MachineType[]; selected: string; onSelect: (id: string) => void; loading: boolean; error: string | null }) {
  const [q, setQ] = useState("");
  const sorted = useMemo(
    () => [...types].sort((a, b) => (a.price_hourly ?? Infinity) - (b.price_hourly ?? Infinity) || a.vcpus - b.vcpus || a.memory_gb - b.memory_gb || a.id.localeCompare(b.id)),
    [types],
  );
  const matches = useMemo(() => {
    const needle = q.trim().toLowerCase();
    return needle ? sorted.filter((t) => `${t.id} ${t.name} ${t.arch} ${t.description}`.toLowerCase().includes(needle)) : sorted;
  }, [sorted, q]);
  const hasDisk = types.some((t) => t.disk_gb != null);
  const cols = hasDisk ? "grid-cols-[minmax(0,1fr)_4rem_5rem_5rem_6rem]" : "grid-cols-[minmax(0,1fr)_4rem_5rem_6rem]";
  return (
    <div className="overflow-hidden rounded-lg border border-[var(--line)] bg-[var(--surface-1)]">
      <div className="border-b border-[var(--divider)] p-2"><SearchInput value={q} onValueChange={setQ} placeholder="Filter machine types" aria-label="Filter machine types" wrapperClassName="w-full" /></div>
      <div className={cx("grid gap-2 border-b border-[var(--divider)] px-3 py-1.5 text-xs font-semibold text-[var(--muted)]", cols)}>
        <span>Type</span><span className="text-right">vCPU</span><span className="text-right">RAM</span>{hasDisk && <span className="text-right">Disk</span>}<span className="text-right">$/hour</span>
      </div>
      <ul role="listbox" aria-label="Machine type" className="max-h-56 overflow-auto">
        {loading && Array.from({ length: 4 }, (_, i) => <li key={i} className="px-3 py-2"><Skeleton className="h-3" style={{ width: `${60 - i * 8}%` }} /></li>)}
        {error && <li className="px-3 py-4 text-center text-[var(--err)]">{error}</li>}
        {!loading && !error && matches.length === 0 && <li className="px-3 py-4 text-center text-[var(--muted)]">No machine types match.</li>}
        {matches.slice(0, SHOWN_TYPES).map((t) => (
          <li key={t.id} role="option" aria-selected={t.id === selected} tabIndex={0} onClick={() => onSelect(t.id)}
            onKeyDown={(e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); onSelect(t.id); } }}
            className={cx("grid cursor-pointer gap-2 px-3 py-1.5 outline-none hover:bg-[var(--hover)] focus-visible:bg-[var(--hover)]", cols,
              t.id === selected && "bg-[var(--selected)] shadow-[inset_2px_0_0_var(--accent)]")}>
            <span className="min-w-0 truncate"><span className="mono text-[13px]">{t.id}</span>{t.description && <span className="ml-2 text-xs text-[var(--muted)]">{t.description}</span>}</span>
            <span className="text-right tabular-nums">{t.vcpus}</span>
            <span className="text-right tabular-nums">{t.memory_gb} GB</span>
            {hasDisk && <span className="text-right tabular-nums">{t.disk_gb != null ? `${t.disk_gb} GB` : "-"}</span>}
            <span className="text-right tabular-nums">{formatPrice(t.price_hourly)}</span>
          </li>
        ))}
      </ul>
      {matches.length > SHOWN_TYPES && <div className="border-t border-[var(--divider)] px-3 py-1.5 text-xs text-[var(--muted)]">Showing the first {SHOWN_TYPES} of {matches.length}, sorted by price and then vCPU. Type in the filter box to narrow the list.</div>}
    </div>
  );
}

function EstimateCard({ estimate }: { estimate: Catalog<Estimate> }) {
  const e = estimate.data;
  return (
    <div className="rounded-lg border border-[var(--accent-line)] bg-[var(--accent-bg)] p-3" aria-live="polite">
      <div className="mb-1 font-medium">Cost estimate</div>
      {estimate.loading && <Skeleton className="h-8 w-2/3" />}
      {estimate.error && <div className="text-[var(--err)]">{estimate.error}</div>}
      {e && (
        e.hourly == null ? <div className="text-[var(--muted)]">{e.note}</div> : (
          <>
            <div className="flex gap-8">
              {([["Hourly", e.hourly], ["Daily", e.daily], ["Monthly", e.monthly]] as const).map(([label, v]) => (
                <div key={label}><div className="text-xs text-[var(--muted)]">{label}</div><div className="text-lg font-semibold tabular-nums">{v == null ? "-" : `${v.toFixed(v < 1 ? 4 : 2)} ${e.currency}`}</div></div>
              ))}
            </div>
            <div className="mt-1 text-xs text-[var(--muted)]">{e.note}</div>
          </>
        )
      )}
    </div>
  );
}

export default function LaunchDialog({ connections, providers, initialConnection, onClose, onLaunched }: {
  connections: Connection[]; providers: ProviderInfo[]; initialConnection?: string; onClose: () => void; onLaunched: (r: LaunchResult) => void;
}) {
  const [connectionId, setConnectionId] = useState(initialConnection ?? connections[0]?.id ?? "");
  const [region, setRegion] = useState("");
  const [typeId, setTypeId] = useState("");
  const [image, setImage] = useState("");
  const [name, setName] = useState("");
  const [diskGb, setDiskGb] = useState("30");
  const [ownKey, setOwnKey] = useState(false);
  const [privateKey, setPrivateKey] = useState("");
  const [passphrase, setPassphrase] = useState("");
  const [cidr, setCidr] = useState("");
  const [ports, setPorts] = useState("");
  const [register, setRegister] = useState(true);
  const [busy, setBusy] = useState(false);
  const [ipBusy, setIpBusy] = useState(false);

  const conn = connections.find((c) => c.id === connectionId);
  const info = providers.find((p) => p.id === conn?.provider);
  const enc = encodeURIComponent;
  const regions = useCatalog<RegionList>(conn ? `/api/instances/regions?connection=${enc(conn.id)}` : null);
  const regionList = regions.data?.regions ?? [];
  const configured = conn ? configuredPlace(conn) : undefined;
  const regionId = regionList.some((r) => r.id === region) ? region : configured && regionList.some((r) => r.id === configured) ? configured : regionList[0]?.id ?? "";
  const scope = conn && regionId ? `connection=${enc(conn.id)}&region=${enc(regionId)}` : null;
  const types = useCatalog<{ types: MachineType[] }>(scope ? `/api/instances/types?${scope}` : null);
  const images = useCatalog<{ images: CloudImage[]; ssh_user: string }>(scope ? `/api/instances/images?${scope}` : null);
  const machine = types.data?.types.find((t) => t.id === typeId);
  const imageList = images.data?.images ?? [];
  const chosenImage = imageList.find((i) => i.id === image) ?? imageList.find((i) => i.default) ?? imageList[0];
  const estimate = useCatalog<Estimate>(scope && machine ? `/api/instances/estimate?${scope}&type=${enc(machine.id)}` : null);

  const parsed = parsePorts(ports);
  const minDisk = Math.max(8, chosenImage?.min_disk_gb ?? 8);
  const disk = Number(diskGb);
  const diskOk = !info?.custom_disk || (Number.isInteger(disk) && disk >= minDisk && disk <= 4000);
  const openToAll = cidr.trim() === "0.0.0.0/0";
  const problem = nameProblem(name);
  const ready = conn && regionId && machine && name.trim() !== "" && problem === undefined && cidr.trim() !== "" && parsed.invalid === null && diskOk && (!ownKey || privateKey.trim() !== "");

  async function fetchMyIp() {
    setIpBusy(true);
    try {
      setCidr(`${(await api<{ ip: string }>("/api/instances/my-ip")).ip}/32`);
    } catch (e) {
      toast.error(e);
    } finally {
      setIpBusy(false);
    }
  }

  async function launch() {
    if (!conn || !machine) return;
    setBusy(true);
    const body: LaunchBody = {
      connection_id: conn.id, name: name.trim(), region: regionId, machine_type: machine.id, image: chosenImage?.id ?? null,
      disk_gb: info?.custom_disk ? disk : Math.max(8, machine.disk_gb ?? 30),
      allowed_cidr: cidr.trim(), extra_ports: parsed.ports,
      ssh_private_key: ownKey ? privateKey : null, ssh_passphrase: ownKey && passphrase ? passphrase : null, register_host: register,
    };
    try {
      onLaunched(await api<LaunchResult>("/api/instances/launch", { method: "POST", body: JSON.stringify(body) }));
      onClose();
    } catch (e) {
      toast.error(e);
      setBusy(false);
    }
  }

  return (
    <Dialog title="Launch instance" onClose={onClose} width={780} dismissOnBackdrop={false}
      description="Creates a virtual machine in your cloud account. The estimate below is the instance price only."
      footer={<><Button onClick={onClose}>Cancel</Button><Button variant="primary" icon={<Rocket />} loading={busy} disabled={!ready} onClick={launch}>{busy ? "Launching" : "Launch"}</Button></>}>
      <div className="space-y-4">
        {(regions.error || images.error) && <Notice tone="err">{regions.error ?? images.error}</Notice>}
        <div className="grid grid-cols-2 gap-4">
          <Field label="Connection" required>
            <Select aria-label="Connection" className="w-full" value={connectionId} onChange={(v) => { setConnectionId(v); setRegion(""); setTypeId(""); setImage(""); }}
              options={connections.map((c) => ({ value: c.id, label: `${c.name} (${c.label})` }))} />
          </Field>
          <Field label={conn?.location_label ?? "Region"} required>
            <Select aria-label={conn?.location_label ?? "Region"} className="w-full" disabled={regions.loading} value={regionId}
              placeholder={regions.loading ? "Loading..." : "Select"}
              onChange={(v) => { setRegion(v); setTypeId(""); setImage(""); }}
              options={regionList.map((r) => ({ value: r.id, label: regionLabel(r) }))} />
          </Field>
        </div>
        <Field label="Instance name" required hint={NAME_HINT} error={problem}>
          <Input aria-label="Instance name" aria-required invalid={problem !== undefined} wrapperClassName="w-full" value={name} maxLength={63} autoComplete="off" spellCheck={false} onChange={(e) => setName(e.target.value)} />
        </Field>
        <div>
          <div className="mb-1 font-medium">Machine type<span aria-hidden className="ml-0.5 text-[var(--err)]">*</span></div>
          <TypePicker types={types.data?.types ?? []} selected={machine?.id ?? ""} onSelect={setTypeId} loading={types.loading} error={types.error} />
        </div>
        <div className="grid grid-cols-2 gap-4">
          <Field label="Image" required>
            <Select aria-label="Image" className="w-full" disabled={images.loading} value={chosenImage?.id ?? ""} placeholder={images.loading ? "Loading..." : "Select"} onChange={setImage}
              options={imageList.map((i) => ({ value: i.id, label: `${i.name}${i.default ? " (default)" : ""}` }))} />
          </Field>
          {info?.custom_disk ? (
            <Field label="Disk size (GB)" required hint={`Between ${minDisk} and 4000 GB.`} error={diskOk ? undefined : `Enter a whole number from ${minDisk} to 4000.`}>
              <Input aria-label="Disk size in GB" type="number" min={minDisk} max={4000} invalid={!diskOk} wrapperClassName="w-full" value={diskGb} onChange={(e) => setDiskGb(e.target.value)} />
            </Field>
          ) : (
            <div className="self-end pb-1.5 text-[var(--muted)]">{machine?.disk_gb != null ? `Disk: ${machine.disk_gb} GB included in the plan` : "Disk: size is fixed by the plan"}</div>
          )}
        </div>

        <fieldset className="space-y-2">
          <legend className="mb-1 font-medium">SSH key</legend>
          <label className="flex items-center gap-2"><input type="radio" name="ssh-key" className="accent-[var(--accent)]" checked={!ownKey} onChange={() => setOwnKey(false)} />Generate a new key pair (stored encrypted on this server)</label>
          <label className="flex items-center gap-2"><input type="radio" name="ssh-key" className="accent-[var(--accent)]" checked={ownKey} onChange={() => setOwnKey(true)} />Use my private key</label>
          {ownKey && (
            <div className="space-y-3 pl-6">
              <div className="space-y-1.5">
                <Field label="Private key" required hint="Stored encrypted on this server so Lakehouse can connect. The public half is installed on the instance.">
                  <TextArea aria-label="Private key" aria-required rows={6} spellCheck={false} autoComplete="off" value={privateKey} onChange={(e) => setPrivateKey(e.target.value)} className="mono" />
                </Field>
                <ConnectionFileLoader label="Private key" onText={setPrivateKey} />
              </div>
              <Field label="Passphrase" hint="Only if the key is encrypted.">
                <Input aria-label="Passphrase" type="password" autoComplete="new-password" wrapperClassName="w-full" value={passphrase} onChange={(e) => setPassphrase(e.target.value)} />
              </Field>
            </div>
          )}
        </fieldset>

        <div className="space-y-2">
          <Field label="Allowed source CIDR" required hint="Only this address range can reach the instance. SSH 22 is always opened.">
            <div className="flex gap-2">
              <Input aria-label="Allowed source CIDR" aria-required wrapperClassName="flex-1" value={cidr} placeholder="203.0.113.7/32" autoComplete="off" spellCheck={false} onChange={(e) => setCidr(e.target.value)} />
              <Button icon={<Wifi />} loading={ipBusy} onClick={() => void fetchMyIp()}>{ipBusy ? "Looking up" : "Use my IP"}</Button>
            </div>
          </Field>
          {openToAll && <Notice tone="err">0.0.0.0/0 opens the instance to the whole internet. Anyone can try to reach SSH and every extra port you open.</Notice>}
        </div>
        <Field label="Extra open ports" hint="Comma separated, for example 8080, 443. SSH 22 is always opened; PostgreSQL stays private and is reached through an SSH tunnel."
          error={parsed.invalid !== null ? `${parsed.invalid} is not a port between 1 and 65535.` : undefined}>
          <Input aria-label="Extra open ports" invalid={parsed.invalid !== null} wrapperClassName="w-full" value={ports} placeholder="8080, 443" autoComplete="off" onChange={(e) => setPorts(e.target.value)} />
        </Field>
        <Check checked={register} onChange={setRegister}>Register as an SSH host</Check>
        {machine && <EstimateCard estimate={estimate} />}
      </div>
    </Dialog>
  );
}
