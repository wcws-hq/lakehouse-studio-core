// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { useState } from "react";
import { EllipsisVertical, Plug, Plus } from "lucide-react";
import { api } from "@/app/lib";
import { Badge, Button, IconButton, IconTile, Menu, Spinner, Table, toast } from "@/components/shell";
import { ConfirmDialog, EmptyState, ErrorBox, useFetch } from "@/components/ml/ui";
import { Toggle } from "@/components/admin/ui";
import { fmtAgo, fmtMs } from "@/components/ai/gateway/ui";
import HostedPanel from "./mcp/HostedPanel";
import ServerDialog from "./mcp/ServerDialog";
import { ServerStatus } from "./mcp/Status";
import { TRANSPORT_LABEL, TRANSPORT_TONE, mcpHref, type McpServer } from "./mcp/types";

export default function McpsTab() {
  const { data, error, reload } = useFetch<{ items: McpServer[] }>("/api/mcp/servers");
  const [dialog, setDialog] = useState<{ server: McpServer | null } | null>(null);
  const [deleting, setDeleting] = useState<McpServer | null>(null);
  const [busy, setBusy] = useState<Set<string>>(new Set());

  async function act(id: string, run: () => Promise<unknown>) {
    setBusy((b) => new Set(b).add(id));
    try { await run(); reload(); } catch (e) { toast.error(e); } finally { setBusy((b) => { const n = new Set(b); n.delete(id); return n; }); }
  }
  const check = (s: McpServer) => act(s.id, async () => {
    const r = await api<McpServer>(`/api/mcp/servers/${s.id}/discover`, { method: "POST" });
    if (r.status === "connected") toast.success(`${s.name} is connected`);
    else toast.error(`Could not connect to ${s.name}`, { description: r.error ?? undefined });
  });
  const setEnabled = (s: McpServer, enabled: boolean) => act(s.id, async () => {
    await api(`/api/mcp/servers/${s.id}`, { method: "PATCH", body: JSON.stringify({ enabled }) });
    toast.success(`${enabled ? "Enabled" : "Disabled"} ${s.name}`);
  });

  return (
    <div>
      <HostedPanel />
      <div className="mb-4 flex items-center gap-2">
        <span className="text-[var(--muted)]">Register MCP servers to give agents and skills their tools. Each server is checked when you add it.</span>
        <Button className="ml-auto" variant="primary" icon={<Plus />} onClick={() => setDialog({ server: null })}>Add server</Button>
      </div>
      {error && <ErrorBox>{error}</ErrorBox>}
      <Table
        rows={data?.items ?? []} rowKey={(s) => s.id} loading={!data && !error}
        columns={[
          { key: "name", header: "Name", width: "19%", cell: (s) => (
            <span className="flex min-w-0 items-center gap-2">
              <IconTile icon={<Plug />} hue="cyan" size="sm" />
              <span className="flex min-w-0 flex-col leading-4">
                <Link href={mcpHref(s.id)} className="truncate font-medium text-[var(--link)] hover:underline">{s.name}</Link>
                {s.description && <span className="truncate text-[12px] text-[var(--muted)]" title={s.description}>{s.description}</span>}
              </span>
            </span>
          ) },
          { key: "transport", header: "Transport", width: "12%", cell: (s) => <Badge tone={TRANSPORT_TONE[s.transport]}>{TRANSPORT_LABEL[s.transport]}</Badge> },
          { key: "status", header: "Status", width: "25%", cell: (s) => (busy.has(s.id) ? <span className="flex items-center gap-2 text-[var(--muted)]"><Spinner size={14} />Working</span> : <ServerStatus server={s} />) },
          { key: "tools", header: "Tools", width: "8%", align: "right", cell: (s) => {
            const allowed = s.tools.filter((t) => t.allowed).length;
            return allowed === s.tools.length ? s.tools.length : <span title={`${allowed} of ${s.tools.length} tools are allowed`}>{allowed} of {s.tools.length}</span>;
          } },
          { key: "enabled", header: "Enabled", width: "11%", cell: (s) => <Toggle checked={s.enabled} disabled={busy.has(s.id)} label={`Enable ${s.name}`} onChange={(v) => setEnabled(s, v)} /> },
          { key: "checked", header: "Last checked", width: "13%", cell: (s) => (s.last_checked ? fmtAgo(s.last_checked) : <span className="text-[var(--muted)]">Never</span>) },
          { key: "latency", header: "Latency", width: "9%", align: "right", cell: (s) => fmtMs(s.latency_ms) },
          { key: "menu", header: <span className="sr-only">Actions</span>, width: "40px", cell: (s) => (
            <Menu align="end" trigger={<IconButton label={`Actions for ${s.name}`} size="sm" icon={<EllipsisVertical />} />} items={[
              { label: "Check health", disabled: busy.has(s.id), onSelect: () => check(s) },
              { label: "Open", href: mcpHref(s.id) },
              { label: "Edit", onSelect: () => setDialog({ server: s }) },
              { type: "separator" },
              { label: "Delete", danger: true, onSelect: () => setDeleting(s) },
            ]} />
          ) },
        ]}
        empty={<EmptyState art="data" title="No MCP servers registered"
          description="Add a remote server over HTTP or SSE, or a local command over stdio. Its tools then become available to agents and skills." />}
      />
      {dialog && <ServerDialog existing={dialog.server} onClose={() => setDialog(null)} onSaved={() => { setDialog(null); reload(); }} />}
      {deleting && (
        <ConfirmDialog title="Delete MCP server" confirmLabel="Delete" onCancel={() => setDeleting(null)}
          message={<>Delete <strong>{deleting.name}</strong>? Agents and skills that use its tools lose them.</>}
          onConfirm={async () => { await api(`/api/mcp/servers/${deleting.id}`, { method: "DELETE" }); setDeleting(null); toast.success(`Deleted ${deleting.name}`); reload(); }} />
      )}
    </div>
  );
}
