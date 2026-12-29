// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useRouter, useSearchParams } from "next/navigation";
import { useState } from "react";
import { CircleAlert, CircleCheck, FileCheck2, FilePlus2, GitPullRequestArrow, TriangleAlert } from "lucide-react";
import { READ_ONLY_REASON, useHasPermission } from "@/components/auth/session";
import { Badge, Button, EmptyState, SearchInput, Skeleton, Table, toast, type Column } from "@/components/shell";
import { Card, Stat, StatRow, StatRowSkeleton, StatusBadge, TablePicker, api, useFetch, whenShort } from "../shared";
import CiPanel from "./CiPanel";
import ContractDetail from "./ContractDetail";
import ContractEditor from "./ContractEditor";
import { STATUS_TONE, contractHref, type Contract, type ContractItem, type Draft } from "./types";

const COLUMNS: Column<ContractItem>[] = [
  { key: "table", header: "Table", cell: (c) => <><div className="mono truncate" title={c.table}>{c.table}</div><div className="truncate text-[12px] text-[var(--muted)]" title={c.owner}>{c.owner ? `Owner ${c.owner}` : "No owner"}</div></> },
  { key: "version", header: "Version", width: "76px", cell: (c) => `v${c.version}` },
  { key: "status", header: "Status", width: "96px", cell: (c) => <Badge tone={STATUS_TONE[c.status]}>{c.status}</Badge> },
  { key: "check", header: "Last check", width: "124px", cell: (c) => (c.last_status ? <StatusBadge status={c.last_status} /> : <span className="text-[var(--muted)]">Not checked</span>) },
  { key: "checked", header: "Checked", width: "132px", cell: (c) => whenShort(c.last_checked_at) },
  { key: "consumers", header: "Consumers", width: "96px", cell: (c) => c.consumers },
  { key: "expectations", header: "Checks", width: "76px", cell: (c) => c.expectations },
];

function Detail({ id, onClose }: { id: number; onClose: () => void }) {
  const c = useFetch<Contract>(`/api/contracts/${id}`);
  if (c.error) return <EmptyState art="search" title="This contract could not be loaded" description={c.error} action={<Button onClick={onClose}>All contracts</Button>} />;
  if (!c.data) return <Skeleton className="h-[240px] w-full" />;
  return <ContractDetail contract={c.data} onChanged={c.reload} onClose={onClose} onDeleted={onClose} />;
}

export default function ContractsPage() {
  const router = useRouter();
  const canWrite = useHasPermission("catalog.write"); // creating a contract needs it; the server answers 403 otherwise
  const table = useSearchParams().get("table") ?? "";
  const list = useFetch<{ contracts: ContractItem[] }>("/api/contracts");
  const [picked, setPicked] = useState("");
  const [creating, setCreating] = useState<Draft | null>(null);
  const [filter, setFilter] = useState("");
  const [busy, setBusy] = useState(false);

  const close = () => { list.reload(); router.push("/quality/contracts"); };
  async function propose(fqn: string) {
    setBusy(true);
    try {
      setCreating(await api<Draft>(`/api/contracts/propose?table=${encodeURIComponent(fqn)}`));
    } catch (e) {
      toast.error(e instanceof Error ? e.message : "Could not read the table");
    } finally {
      setBusy(false);
    }
  }

  if (creating) {
    return <ContractEditor initial={creating} onCancel={() => setCreating(null)}
      onSaved={(c) => { setCreating(null); toast.success("Contract created"); list.reload(); router.push(contractHref(c.table)); }} />;
  }
  if (list.error && !list.data) return <EmptyState art="search" title="Contracts could not be loaded" description={list.error} />;
  if (table && !list.data) return <Skeleton className="h-[240px] w-full" />;

  const contracts = list.data?.contracts ?? [];
  if (table && list.data) {
    const found = contracts.find((c) => c.table === table);
    if (found) return <Detail id={found.id} onClose={close} />;
    return (
      <Card>
        <EmptyState art="list" title={`No contract for ${table}`} description="A contract records the schema, expectations and freshness the table promises to its readers."
          action={<div className="flex gap-2"><Button variant="primary" icon={<FilePlus2 />} loading={busy} disabled={!canWrite} title={canWrite ? undefined : READ_ONLY_REASON} onClick={() => void propose(table)}>Create from current table</Button><Button onClick={close}>All contracts</Button></div>} />
      </Card>
    );
  }

  const needle = filter.trim().toLowerCase();
  const rows = contracts.filter((c) => !needle || c.table.toLowerCase().includes(needle) || c.owner.toLowerCase().includes(needle));
  const count = (s: ContractItem["last_status"]) => contracts.filter((c) => c.status === "active" && c.last_status === s).length;
  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap items-center gap-2">
        <SearchInput value={filter} onValueChange={setFilter} placeholder="Filter by table or owner" />
        <div className="ml-auto flex flex-wrap items-center gap-2">
          <TablePicker value={picked} onChange={setPicked} placeholder="Choose a table for a new contract" />
          <Button variant="primary" icon={<FilePlus2 />} disabled={!picked || !canWrite} title={canWrite ? undefined : READ_ONLY_REASON} loading={busy} onClick={() => void propose(picked)}>Create from current table</Button>
        </div>
      </div>
      {contracts.length > 0 ? (
        <StatRow>
          <Stat label="Contracts" value={contracts.length} icon={<FileCheck2 />} hue="blue" />
          <Stat label="Compatible" value={count("compatible")} icon={<CircleCheck />} hue="emerald" tone="ok" />
          <Stat label="With drift" value={count("drift")} icon={<TriangleAlert />} hue="amber" tone="warn" />
          <Stat label="Breaking" value={count("breaking")} icon={<CircleAlert />} hue="rose" tone="err" />
        </StatRow>
      ) : !list.data && <StatRowSkeleton />}
      <Card title="Contracts" icon={<FileCheck2 />} hue="blue" hint="Select a contract to compare its table with what it promises." flush>
        <Table columns={COLUMNS} rows={rows} rowKey={(c) => String(c.id)} onRowClick={(c) => router.push(contractHref(c.table))} loading={!list.data}
          empty={<EmptyState compact art="folder" title={contracts.length ? "No contract matches the filter" : "No data contracts yet"}
            description={contracts.length ? undefined : "Pick a table above to start a contract from its current schema. Active contracts are checked daily and by the CI check below."} />} />
      </Card>
      <Card title="CI check" icon={<GitPullRequestArrow />} hue="violet" hint="Fail a pipeline before it ships a change that breaks readers.">
        <CiPanel />
      </Card>
    </div>
  );
}
