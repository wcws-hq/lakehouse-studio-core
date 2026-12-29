// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { useMemo, useState } from "react";
import { Bot, MoreHorizontal, Plus, Rocket, Square, Trash2, TriangleAlert } from "lucide-react";
import { api } from "@/app/lib";
import { Badge, Button, IconButton, IconTile, Menu, Table, Tooltip, toast, type SortState } from "@/components/shell";
import { ConfirmDialog, EmptyState, ErrorBox, SearchBox, useFetch } from "@/components/ml/ui";
import { fmtAgo } from "../gateway/ui";
import SetupBanner from "./agent/SetupBanner";
import { TOOLS_WARNING, agentHref, agentPath, lacksToolSupport, modelLabel, toolCount } from "./agent/config";
import type { Agent, AgentsStatus } from "./agent/types";

const SORT: Record<string, (a: Agent) => string | number> = {
  name: (a) => a.name.toLowerCase(),
  version: (a) => a.version,
  runs: (a) => a.run_count,
  last_run: (a) => (a.last_run_at ? new Date(a.last_run_at).getTime() : 0),
};

/** Body of the Agents tab on the AI Gateway page: every agent with its deployment state and run counts. */
export default function AgentsTab() {
  const status = useFetch<AgentsStatus>("/api/agents/status");
  const list = useFetch<{ items: Agent[] }>("/api/agents");
  const [q, setQ] = useState("");
  const [sort, setSort] = useState<SortState>({ key: "name", dir: "asc" });
  const [deleting, setDeleting] = useState<Agent | null>(null);
  const [busy, setBusy] = useState<string | null>(null);

  const rows = useMemo(() => {
    const needle = q.trim().toLowerCase();
    const items = (list.data?.items ?? []).filter((a) => !needle || `${a.name} ${a.description} ${a.model}`.toLowerCase().includes(needle));
    const dir = sort.dir === "asc" ? 1 : -1;
    const key = SORT[sort.key] ?? SORT.name;
    return [...items].sort((a, b) => (key(a) < key(b) ? -dir : key(a) > key(b) ? dir : 0));
  }, [list.data, q, sort]);

  async function toggleDeploy(a: Agent) {
    setBusy(a.name);
    try {
      await api(`${agentPath(a.name)}/${a.deployed ? "undeploy" : "deploy"}`, { method: "POST", body: a.deployed ? undefined : JSON.stringify({}) });
      toast.success(a.deployed ? `Undeployed ${a.name}` : `Deployed ${a.name}`);
      list.reload();
    } catch (e) { toast.error(e); } finally { setBusy(null); }
  }

  return (
    <div>
      {status.data && !status.data.chat_ready && <SetupBanner status={status.data} />}
      {status.error && <div className="mb-4"><ErrorBox>{status.error}</ErrorBox></div>}
      <div className="mb-4 flex items-center gap-2">
        <SearchBox value={q} onChange={setQ} placeholder="Search agents" className="w-[420px] max-w-full" />
        <Button className="ml-auto" variant="primary" icon={<Plus />} href="/ai-gateway/agents/new">Create agent</Button>
      </div>
      <Table
        rows={rows} rowKey={(a) => a.name} sort={sort} onSort={setSort} loading={!list.data && !list.error} error={list.error}
        columns={[
          { key: "name", header: "Name", width: "16%", sortable: true, cell: (a) => (
            <span className="flex min-w-0 items-center gap-2">
              <IconTile icon={<Bot />} hue="violet" size="sm" />
              <Link href={agentHref(a.name)} className="truncate font-medium text-[var(--link)] hover:underline">{a.name}</Link>
            </span>
          ) },
          { key: "description", header: "Description", width: "22%", cell: (a) => <span title={a.description}>{a.description || <span className="text-[var(--muted)]">-</span>}</span> },
          { key: "model", header: "Model", width: "14%", cell: (a) => (
            <span className="flex min-w-0 items-center gap-1">
              <span className="truncate">{modelLabel(a.model)}</span>
              {status.data && lacksToolSupport(a.model, a.tools, status.data.models) && (
                <Tooltip label={TOOLS_WARNING}><span className="text-[var(--warn)] [&_svg]:size-4"><TriangleAlert /></span></Tooltip>
              )}
            </span>
          ) },
          { key: "tools", header: "Tools", width: "7%", align: "right", cell: (a) => toolCount(a.tools) },
          { key: "version", header: "Version", width: "8%", sortable: true, cell: (a) => `v${a.version}` },
          { key: "deployed", header: "Status", width: "12%", cell: (a) => a.deployed
            ? <Badge tone="ok" dot>Deployed v{a.deployed_version}</Badge>
            : <Badge>Not deployed</Badge> },
          { key: "last_run", header: "Last run", width: "10%", sortable: true, cell: (a) => fmtAgo(a.last_run_at) },
          { key: "runs", header: "Runs", width: "7%", align: "right", sortable: true, cell: (a) => a.run_count.toLocaleString("en-US") },
          { key: "menu", header: "", width: "4%", align: "right", cell: (a) => (
            <Menu align="end" trigger={<IconButton label={`Actions for ${a.name}`} size="sm" icon={<MoreHorizontal />} disabled={busy === a.name} />} items={[
              { label: "Open", icon: <Bot />, href: agentHref(a.name) },
              { label: a.deployed ? "Undeploy" : "Deploy", icon: a.deployed ? <Square /> : <Rocket />, onSelect: () => { void toggleDeploy(a); } },
              { type: "separator" },
              { label: "Delete", icon: <Trash2 />, danger: true, onSelect: () => setDeleting(a) },
            ]} />
          ) },
        ]}
        empty={(list.data?.items.length ?? 0) === 0 ? (
          <EmptyState art="list" title="No agents yet"
            description="An agent is a model with instructions and tools such as SQL, MCP servers, Vyx spaces, search indexes and skills. Build one, run it, then deploy it as an endpoint."
            action={<Button variant="primary" icon={<Plus />} href="/ai-gateway/agents/new">Create agent</Button>} />
        ) : <EmptyState art="search" compact title="No agents match" description="Change the search." />}
      />
      {deleting && (
        <ConfirmDialog title="Delete agent" confirmLabel="Delete" onCancel={() => setDeleting(null)}
          message={<>Delete <b>{deleting.name}</b>, all of its versions, runs and conversations? If it is deployed, its endpoint stops working. This cannot be undone.</>}
          onConfirm={async () => { await api(agentPath(deleting.name), { method: "DELETE" }); setDeleting(null); toast.success(`Deleted ${deleting.name}`); list.reload(); }} />
      )}
    </div>
  );
}
