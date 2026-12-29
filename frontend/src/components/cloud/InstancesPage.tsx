// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Copy, RefreshCw, Rocket } from "lucide-react";
import { useRouter, useSearchParams } from "next/navigation";
import { useEffect, useRef, useState } from "react";
import { api } from "@/app/lib";
import { ConfirmDialog, useFetch } from "@/components/admin/ui";
import { useHasPermission } from "@/components/auth/session";
import Notice from "@/components/compute/Notice";
import { Pagination, usePaging } from "@/components/compute/ui";
import { Badge, Button, Chip, copyText, EmptyState, IconButton, SearchInput, Select, Spinner, Table, Tooltip, toast, type BadgeTone, type Column, type MenuEntry } from "@/components/shell";
import { timeAgo } from "@/components/workspace/ui";
import ConnectionDialog from "./ConnectionDialog";
import { configuredPlace, formatPrice, regionLabel, useCatalog, type RegionList } from "./InstancesData";
import LaunchDialog, { type LaunchResult } from "./LaunchDialog";
import { ProviderTile } from "./providers";
import RowActions from "./RowActions";
import type { CloudInstance, Connection, InstanceList, InstanceState, ProviderInfo } from "./types";

type Action = "start" | "stop" | "reboot" | "terminate";
type Pending = { instance: CloudInstance; action: Exclude<Action, "start"> };
type Adopt = { name?: string; host?: string };

const STATE_TONE: Record<InstanceState, BadgeTone> = {
  pending: "info", running: "ok", stopping: "info", stopped: "neutral", terminating: "err", terminated: "neutral", unknown: "neutral",
};
const TRANSIENT: InstanceState[] = ["pending", "stopping", "terminating"];
const STATE_OPTIONS = [{ value: "", label: "All" }, ...(Object.keys(STATE_TONE) as InstanceState[]).map((s) => ({ value: s, label: s[0].toUpperCase() + s.slice(1) }))];
const CONFIRM_COPY: Record<Pending["action"], { title: string; label: string; body: (name: string) => string }> = {
  stop: { title: "Stop instance", label: "Stop", body: (n) => `Stop ${n}? It keeps its disk and can be started again, but its public address may change.` },
  reboot: { title: "Reboot instance", label: "Reboot", body: (n) => `Reboot ${n}? Running connections and jobs on it are interrupted.` },
  terminate: { title: "Terminate instance", label: "Terminate", body: (n) => `Terminate ${n}? The instance and its disk are deleted and cannot be recovered. A host registered for it is removed too.` },
};
const ACTION_PROGRESS: Record<Action, string> = { start: "Starting", stop: "Stopping", reboot: "Rebooting", terminate: "Terminating" };

const keyOf = (i: Pick<CloudInstance, "connection_id" | "region" | "id">) => `${i.connection_id}|${i.region}|${i.id}`;

function StateBadge({ state }: { state: InstanceState }) {
  const transient = TRANSIENT.includes(state);
  return (
    <Badge tone={STATE_TONE[state]} dot={!transient} icon={transient ? <Spinner size={10} className="text-current" /> : undefined}>
      {state[0].toUpperCase() + state.slice(1)}
    </Badge>
  );
}

export default function InstancesPage() {
  const canManage = useHasPermission("engines.manage");
  const router = useRouter();
  const providers = useFetch<{ providers: ProviderInfo[] }>("/api/clouds/providers");
  const clouds = useFetch<{ connections: Connection[] }>("/api/clouds");
  const requested = useSearchParams().get("connection");
  const [picked, setConnectionId] = useState(requested ?? "all");
  const [region, setRegion] = useState("");
  const [state, setState] = useState("");
  const [q, setQ] = useState("");
  const [managed, setManaged] = useState(false);
  const [list, setList] = useState<{ path: string; data: InstanceList } | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [tick, setTick] = useState(0);
  const [busy, setBusy] = useState<string | null>(null);
  const [pending, setPending] = useState<Pending | null>(null);
  const [launching, setLaunching] = useState(false);
  const [adopt, setAdopt] = useState<Adopt | null>(null);
  const inflight = useRef(new Set<string>());

  const infos = providers.data?.providers ?? [];
  const accounts = (clouds.data?.connections ?? []).filter((c) => c.provider !== "custom");
  const launchable = accounts.filter((c) => infos.find((p) => p.id === c.provider)?.supports_instances === true);
  const connectionId = clouds.data && !accounts.some((c) => c.id === picked) ? "all" : picked;
  const selected = accounts.find((c) => c.id === connectionId);
  const regions = useCatalog<RegionList>(selected ? `/api/instances/regions?connection=${encodeURIComponent(selected.id)}` : null);

  const params = new URLSearchParams({ connection: connectionId });
  if (region) params.set("region", region);
  if (state) params.set("state", state);
  if (managed) params.set("managed", "true");
  const path = `/api/instances?${params}`;
  const current = list?.path === path ? list.data : null;
  const anyTransient = current?.instances.some((i) => TRANSIENT.includes(i.state)) ?? false;
  const intervalMs = anyTransient ? 5000 : 15000;

  useEffect(() => {
    let alive = true;
    const load = () =>
      api<InstanceList>(path)
        .then((data) => { if (alive) { setList({ path, data }); setLoadError(null); } })
        .catch((e: Error) => { if (alive) setLoadError(e.message); });
    load();
    const id = setInterval(load, intervalMs);
    return () => { alive = false; clearInterval(id); };
  }, [path, intervalMs, tick]);

  const needle = q.trim().toLowerCase();
  const rows = (current?.instances ?? []).filter((i) => `${i.name} ${i.id} ${i.public_ip ?? ""} ${i.machine_type} ${i.connection_name}`.toLowerCase().includes(needle));

  function replaceRow(fresh: CloudInstance) {
    setList((l) => l && { ...l, data: { ...l.data, instances: l.data.instances.map((i) => (keyOf(i) === keyOf(fresh) ? fresh : i)) } });
  }

  /** Runs a power action. A failed call already shows the server message as a toast and then rejects. */
  async function run(instance: CloudInstance, action: Action) {
    const key = keyOf(instance);
    if (inflight.current.has(key)) return; // a second click while the first call is still running must not send the action again
    inflight.current.add(key);
    setBusy(key);
    try {
      replaceRow(await api<CloudInstance>("/api/instances/action", {
        method: "POST",
        body: JSON.stringify({ connection_id: instance.connection_id, region: instance.region, instance_id: instance.id, action, confirm: action === "terminate" }),
      }));
      toast.success(`${ACTION_PROGRESS[action]} ${instance.name || instance.id}`);
    } finally {
      inflight.current.delete(key);
      setBusy(null);
    }
  }

  async function start(instance: CloudInstance) {
    try {
      await run(instance, "start");
    } catch (e) {
      toast.error(e);
    }
  }

  function menuFor(i: CloudInstance): MenuEntry[] {
    const items: MenuEntry[] = [];
    if (i.state === "stopped") items.push({ label: "Start", onSelect: () => void start(i) });
    if (i.state === "running") {
      items.push({ label: "Stop", onSelect: () => setPending({ instance: i, action: "stop" }) });
      items.push({ label: "Reboot", onSelect: () => setPending({ instance: i, action: "reboot" }) });
    }
    if (i.host_id) items.push({ label: "Open host", href: `/compute/clouds/${i.host_id}` });
    else if (i.public_ip) {
      const host = i.public_ip;
      items.push({ label: "Adopt as host", onSelect: () => setAdopt({ name: i.name.replace(/[^A-Za-z0-9_.-]/g, "-").slice(0, 63), host }) });
    }
    if (i.state !== "terminated" && i.state !== "terminating") items.push({ label: "Terminate", danger: true, onSelect: () => setPending({ instance: i, action: "terminate" }) });
    return items;
  }

    const defaultPlace = selected ? configuredPlace(selected) : undefined;
  const regionOptions = [
    { value: "", label: defaultPlace ? `Default (${defaultPlace})` : "Default" },
    { value: "*", label: "All" },
    ...(regions.data?.regions ?? []).map((r) => ({ value: r.id, label: regionLabel(r) })),
  ];
  const paging = usePaging(rows.length);
  const shown = rows.slice(paging.start, paging.start + paging.size);
  const filtered = needle !== "" || state !== "" || managed;

  const columns: Column<CloudInstance>[] = [
    { key: "name", header: "Name", width: "22%", cell: (i) => (
      <>
        <div className="flex min-w-0 items-center gap-2"><span className="truncate font-medium">{i.name || i.id}</span>{i.managed && <Badge tone="violet">managed</Badge>}</div>
        <div className="mono truncate text-xs text-[var(--muted)]" title={i.id}>{i.id}</div>
      </>
    ) },
    { key: "connection", header: "Connection", width: "15%", cell: (i) => (
      <div className="flex min-w-0 items-center gap-2.5">
        <ProviderTile id={i.provider} size="sm" />
        <div className="min-w-0"><div className="truncate">{i.connection_name}</div><div className="truncate text-xs text-[var(--muted)]">{i.region}</div></div>
      </div>
    ) },
    { key: "state", header: "State", width: "120px", cell: (i) => <StateBadge state={i.state} /> },
    { key: "type", header: "Type", cell: (i) => {
      const spec = [i.vcpus != null || i.memory_gb != null ? `${i.vcpus ?? "?"} vCPU, ${i.memory_gb ?? "?"} GB` : null, i.price_hourly != null ? `${formatPrice(i.price_hourly)}/h` : null].filter(Boolean).join(" · ");
      return <><div className="mono truncate">{i.machine_type}</div>{spec && <div className="truncate text-xs text-[var(--muted)]">{spec}</div>}</>;
    } },
    { key: "ip", header: "Public IP", width: "150px", cell: (i) => i.public_ip
      ? <span className="inline-flex items-center gap-1"><span className="mono">{i.public_ip}</span><IconButton label={`Copy ${i.public_ip}`} size="sm" icon={<Copy />} onClick={() => copyText(i.public_ip ?? "", "IP address")} /></span>
      : <span className="text-[var(--muted)]">-</span> },
    { key: "created", header: "Created", width: "125px", cell: (i) => <span className="text-[var(--muted)]">{i.created_at ? timeAgo(Date.parse(i.created_at)) : "-"}</span> },
    { key: "actions", header: <span className="sr-only">Actions</span>, width: "44px", align: "right", cell: (i) => (
      busy === keyOf(i) ? <Spinner size={14} label="Working" /> : <RowActions label={`Actions for ${i.name || i.id}`} items={menuFor(i)} />
    ) },
  ];

  const empty = accounts.length === 0
    ? <EmptyState art="data" title="No cloud accounts are connected" description="Add a connection to see and launch instances."
        action={<Button variant="primary" href="/compute/clouds">Add a connection</Button>} />
    : filtered
      ? <EmptyState compact art="search" title="No instances match these filters" description="Clear a filter or search for something else." />
      : <EmptyState art="list" title="No instances here" description="Nothing is running in this region. Launch one, or pick another region or connection."
          action={<Button variant="primary" icon={<Rocket />} disabled={launchable.length === 0} onClick={() => setLaunching(true)}>Launch instance</Button>} />;

  return (
    <div>
      <div className="flex flex-wrap items-center gap-2">
        <SearchInput value={q} onValueChange={(v) => { setQ(v); paging.reset(); }} placeholder="Filter instances" aria-label="Filter instances" wrapperClassName="w-[200px]" />
        <Select aria-label="Connection" prefix={<span className="text-[var(--muted)]">Connection</span>} value={connectionId} onChange={(v) => { setConnectionId(v); setRegion(""); paging.reset(); }}
          options={[{ value: "all", label: "All" }, ...accounts.map((c) => ({ value: c.id, label: `${c.name} (${c.label})` }))]} />
        <Select aria-label={selected ? selected.location_label : "Region"} prefix={<span className="text-[var(--muted)]">{selected ? selected.location_label : "Region"}</span>} value={region}
          onChange={(v) => { setRegion(v); paging.reset(); }} disabled={regions.loading} options={regionOptions} />
        <Select aria-label="State" prefix={<span className="text-[var(--muted)]">State</span>} value={state} onChange={(v) => { setState(v); paging.reset(); }} options={STATE_OPTIONS} />
        <Tooltip label="Only instances created by Lakehouse Studio"><Chip selected={managed} onClick={() => { setManaged(!managed); paging.reset(); }}>Managed only</Chip></Tooltip>
        <div className="ml-auto flex flex-wrap items-center gap-2">
          <Button icon={<RefreshCw />} aria-label="Refresh instances" onClick={() => setTick((t) => t + 1)}>Refresh</Button>
          <Button disabled={infos.length === 0 || !canManage} onClick={() => setAdopt({})}>Adopt host by IP</Button>
          <Button variant="primary" icon={<Rocket />} disabled={launchable.length === 0 || !canManage} title={launchable.length === 0 ? "Add a cloud connection first" : undefined} onClick={() => setLaunching(true)}>Launch instance</Button>
        </div>
      </div>

      {(providers.error || clouds.error || regions.error) && <Notice className="mt-3">{providers.error ?? clouds.error ?? regions.error}</Notice>}
      {loadError && <Notice className="mt-3">{loadError}</Notice>}
      {current?.errors.map((e) => <Notice key={e.connection_id} className="mt-3"><b>{e.connection_name}:</b> {e.message}</Notice>)}

      <div className="mt-4 overflow-hidden rounded-xl border border-[var(--line)] bg-[var(--surface-1)] [&_thead_th]:bg-[var(--surface-1)] [&_table]:min-w-[840px]">
        <Table columns={columns} rows={shown} rowKey={keyOf} loading={!current && !loadError} empty={current ? empty : undefined} />
      </div>
      <Pagination paging={paging} total={rows.length} noun="instances" />

      {pending && (
        <ConfirmDialog title={CONFIRM_COPY[pending.action].title} confirmLabel={CONFIRM_COPY[pending.action].label} onClose={() => setPending(null)}
          body={CONFIRM_COPY[pending.action].body(pending.instance.name || pending.instance.id)}
          onConfirm={() => run(pending.instance, pending.action)} />
      )}
      {launching && (
        <LaunchDialog connections={launchable} providers={infos} initialConnection={selected && launchable.includes(selected) ? selected.id : undefined} onClose={() => setLaunching(false)}
          onLaunched={(r: LaunchResult) => {
            toast.success(`Launched ${r.instance.name}`, {
              description: "Its public address appears when the cloud assigns it.",
              action: r.host_id ? { label: "Open host", href: `/compute/clouds/${r.host_id}` } : undefined,
            });
            setTick((t) => t + 1);
          }} />
      )}
      {adopt && (
        <ConnectionDialog providers={infos} provider="custom" initial={{ name: adopt.name, values: adopt.host ? { host: adopt.host } : undefined }}
          onClose={() => setAdopt(null)} onSaved={(c) => router.push(`/compute/clouds/${c.id}`)} />
      )}
    </div>
  );
}
