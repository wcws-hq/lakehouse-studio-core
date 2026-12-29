// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useCallback, useEffect, useMemo, useState, type ReactNode } from "react";
import { useRouter } from "next/navigation";
import { Cable, HeartPulse, Pencil, Play, Plug, ShieldCheck, Trash2 } from "lucide-react";
import { api } from "@/app/lib";
import { Badge, Button, EmptyState, Page, PageHeader, Table, toast } from "@/components/shell";
import { ConfirmDialog, ErrorBox } from "@/components/ml/ui";
import { ObjectAccessDialog } from "@/components/rbac/ObjectAccessDialog";
import { Toggle } from "@/components/admin/ui";
import { Card, Check, PageSkeleton, fmtAgo, fmtDate, fmtMs } from "@/components/ai/gateway/ui";
import ServerDialog from "./ServerDialog";
import { ServerStatus } from "./Status";
import ToolCallDialog from "./ToolCallDialog";
import { TRANSPORT_LABEL, type McpCallResult, type McpServer, type McpTool } from "./types";

const AUTH_LABEL = { none: "None", bearer: "Bearer token", header: "Custom header" } as const;

function Summary({ rows }: { rows: [string, ReactNode][] }) {
  return (
    <dl className="grid grid-cols-[160px_minmax(0,1fr)] gap-x-4 gap-y-2">
      {rows.map(([k, v]) => (
        <div key={k} className="contents">
          <dt className="text-[var(--muted)]">{k}</dt>
          <dd className="min-w-0 break-words">{v}</dd>
        </div>
      ))}
    </dl>
  );
}

export default function McpDetail({ id }: { id: string }) {
  const router = useRouter();
  const [server, setServer] = useState<McpServer | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [busy, setBusy] = useState<"discover" | "save" | "enable" | null>(null);
  const [editing, setEditing] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const [permissions, setPermissions] = useState(false);
  const [testing, setTesting] = useState<McpTool | null>(null);
  const [selected, setSelected] = useState<string[]>([]);

  const adopt = useCallback((s: McpServer) => { setServer(s); setSelected(s.tools.filter((t) => t.allowed).map((t) => t.name)); }, []);

  useEffect(() => {
    let alive = true;
    api<McpServer>(`/api/mcp/servers/${encodeURIComponent(id)}`).then((s) => { if (alive) adopt(s); }).catch((e: Error) => { if (alive) setLoadError(e.message); });
    return () => { alive = false; };
  }, [id, adopt]);

  const initial = useMemo(() => (server ? server.tools.filter((t) => t.allowed).map((t) => t.name) : []), [server]);
  const dirty = !!server && (selected.length !== initial.length || selected.some((n) => !initial.includes(n)));

  async function run<T>(kind: NonNullable<typeof busy>, fn: () => Promise<T>, then: (r: T) => void) {
    setBusy(kind);
    try { then(await fn()); } catch (e) { toast.error(e); } finally { setBusy(null); }
  }
  const checked = (u: McpServer) => {
    adopt(u);
    if (u.status === "connected") toast.success(`${u.name} is connected`);
    else toast.error(`Could not connect to ${u.name}`, { description: u.error ?? undefined });
  };
  const discover = () => run("discover", () => api<McpServer>(`/api/mcp/servers/${id}/discover`, { method: "POST" }), checked);
  const setEnabled = (enabled: boolean) => run("enable", () => api<McpServer>(`/api/mcp/servers/${id}`, { method: "PATCH", body: JSON.stringify({ enabled }) }), (u) => { adopt(u); toast.success(`${enabled ? "Enabled" : "Disabled"} ${u.name}`); });
  const saveAllowed = () => {
    if (!server) return;
    // Every tool selected means "all tools", so tools discovered later are allowed too.
    const tools = selected.length === server.tools.length ? null : selected;
    return run("save", () => api<McpServer>(`/api/mcp/servers/${id}/allowed-tools`, { method: "PUT", body: JSON.stringify({ tools }) }), (u) => { adopt(u); toast.success("Allowed tools saved"); });
  };

  const crumbs = [{ label: "AI Gateway", href: "/ai-gateway" }, { label: "MCP servers", href: "/ai-gateway?tab=mcps" }, { label: server?.name ?? id }];

  if (loadError) return <Page><PageHeader breadcrumb={crumbs} icon={<Plug />} iconHue="cyan" title={id} /><ErrorBox>{loadError}</ErrorBox></Page>;
  if (!server) return <Page><PageHeader breadcrumb={crumbs} icon={<Plug />} iconHue="cyan" title={id} /><PageSkeleton /></Page>;

  const s = server;
  const remote = s.transport !== "stdio";
  const allSelected = s.tools.length > 0 && selected.length === s.tools.length;

  return (
    <Page>
      <PageHeader breadcrumb={crumbs} icon={<Plug />} iconHue="cyan" title={s.name} description={s.description || `${TRANSPORT_LABEL[s.transport]} MCP server`}
        actions={<>
          <Button icon={<HeartPulse />} loading={busy === "discover"} onClick={discover}>Check health</Button>
          <Button icon={<Pencil />} onClick={() => setEditing(true)}>Edit</Button>
          <Button icon={<ShieldCheck />} onClick={() => setPermissions(true)}>Permissions</Button>
          <Button variant="danger" icon={<Trash2 />} onClick={() => setDeleting(true)}>Delete</Button>
        </>} />

      <Card title="Connection" icon={<Cable />} hue="cyan" className="mb-6">
        <Summary rows={[
          ["Status", <ServerStatus key="st" server={s} showError={false} />],
          ...(s.error ? [["Error", <span key="er" className="whitespace-pre-wrap text-[var(--err)]">{s.error}</span>] as [string, ReactNode]] : []),
          ["Enabled", <Toggle key="en" checked={s.enabled} disabled={busy === "enable"} label="Enabled" onChange={setEnabled} />],
          ["Transport", <Badge key="tr">{TRANSPORT_LABEL[s.transport]}</Badge>],
          ...(remote
            ? [
                ["URL", <span key="url" className="mono text-[12px]">{s.url}</span>] as [string, ReactNode],
                ["Authentication", s.auth_type === "none" ? "None" : (
                  <span key="au" className="flex flex-wrap items-center gap-2">
                    {AUTH_LABEL[s.auth_type]}{s.auth_type === "header" && s.auth_header_name && <span className="mono text-[12px]">{s.auth_header_name}</span>}
                    {s.has_secret ? <Badge tone="ok">Saved</Badge> : <Badge tone="warn">No secret saved</Badge>}
                  </span>
                )] as [string, ReactNode],
              ]
            : [
                ["Command", <span key="cmd" className="mono text-[12px]">{[s.command, ...s.args].join(" ")}</span>] as [string, ReactNode],
                ["Environment", s.env_keys.length ? (
                  <span key="env" className="flex flex-wrap gap-1.5">{s.env_keys.map((k) => <span key={k} className="mono rounded bg-[var(--tag-bg)] px-1.5 text-[12px]">{k}</span>)}<Badge tone="ok">Values saved</Badge></span>
                ) : <span className="text-[var(--muted)]">None</span>] as [string, ReactNode],
              ]),
          ["Last checked", s.last_checked ? `${fmtDate(s.last_checked)} (${fmtAgo(s.last_checked)})` : "Never"],
          ["Latency", fmtMs(s.latency_ms)],
          ["Tools", `${s.tools.length} discovered, ${initial.length} allowed`],
        ]} />
      </Card>

      <section>
        <div className="mb-3 flex flex-wrap items-center gap-2">
          <h2 className="text-[14px] font-semibold">Tools</h2>
          <span className="text-[var(--muted)]">Only allowed tools are offered to agents and skills.</span>
          <div className="ml-auto flex items-center gap-2">
            <Button size="sm" disabled={s.tools.length === 0 || allSelected} onClick={() => setSelected(s.tools.map((t) => t.name))}>Select all</Button>
            <Button size="sm" disabled={selected.length === 0} onClick={() => setSelected([])}>Select none</Button>
            <Button variant="primary" disabled={!dirty} loading={busy === "save"} onClick={saveAllowed}>Save allowed tools</Button>
            <Button loading={busy === "discover"} onClick={discover}>Refresh tools</Button>
          </div>
        </div>
        <Table
          rows={s.tools} rowKey={(t) => t.name}
          columns={[
            { key: "allow", header: <span className="sr-only">Allowed</span>, width: "44px", cell: (t) => (
              <Check checked={selected.includes(t.name)} onChange={(v) => setSelected((cur) => (v ? [...cur, t.name] : cur.filter((n) => n !== t.name)))}><span className="sr-only">Allow {t.name}</span></Check>
            ) },
            { key: "name", header: "Tool", width: "24%", cell: (t) => <span className="mono text-[12px]">{t.name}</span> },
            { key: "desc", header: "Description", cell: (t) => <span title={t.description}>{t.description}</span> },
            { key: "args", header: "Arguments", width: "22%", cell: (t) => {
              const props = Object.keys((t.input_schema as { properties?: object }).properties ?? {});
              return props.length ? <span className="mono text-[12px]" title={props.join(", ")}>{props.join(", ")}</span> : <span className="text-[var(--muted)]">None</span>;
            } },
            { key: "test", header: <span className="sr-only">Test</span>, width: "90px", cell: (t) => <Button size="sm" icon={<Play />} onClick={() => setTesting(t)}>Test</Button> },
          ]}
          empty={<EmptyState art="data" compact title="No tools discovered"
            description={s.status === "error" ? "The last connection attempt failed. Fix the connection and check health again." : s.enabled ? "Use Refresh tools to connect and list what this server offers." : "This server is disabled. Enable it, then refresh its tools."} />}
        />
      </section>

      {editing && <ServerDialog existing={s} onClose={() => setEditing(false)} onSaved={(u) => { setEditing(false); adopt(u); }} />}
      {permissions && <ObjectAccessDialog open kind="mcp-server" objectId={s.id} title={s.name} onClose={() => setPermissions(false)} />}
      {deleting && (
        <ConfirmDialog title="Delete MCP server" confirmLabel="Delete" onCancel={() => setDeleting(false)}
          message={<>Delete <strong>{s.name}</strong>? Agents and skills that use its tools lose them.</>}
          onConfirm={async () => { await api(`/api/mcp/servers/${s.id}`, { method: "DELETE" }); toast.success(`Deleted ${s.name}`); router.push("/ai-gateway?tab=mcps"); }} />
      )}
      {testing && (
        <ToolCallDialog title={`Test ${testing.name}`} description={testing.description || undefined} schema={testing.input_schema} onClose={() => setTesting(null)}
          run={async (args) => {
            const r = await api<McpCallResult>(`/api/mcp/servers/${s.id}/call`, { method: "POST", quiet: true, body: JSON.stringify({ tool: testing.name, arguments: args }) });
            return {
              ok: r.ok && !r.is_error, error: r.error, duration_ms: r.duration_ms,
              sections: [
                { label: "Content", value: r.content.length ? r.content.map((c) => (c.type === "text" && typeof c.text === "string" ? c.text : JSON.stringify(c, null, 2))).join("\n\n") : null },
                { label: "Structured result", value: r.structured },
              ],
            };
          }} />
      )}
    </Page>
  );
}
