// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useRef, useState } from "react";
import { Plus, X } from "lucide-react";
import { api } from "@/app/lib";
import { Button, Dialog, IconButton, Input, Select, TextArea, toast } from "@/components/shell";
import { Field } from "@/components/ml/ui";
import { Toggle } from "@/components/admin/ui";
import { TRANSPORT_LABEL, type McpAuthType, type McpServer, type McpTransport } from "./types";

type EnvRow = { key: string; value: string; existing: boolean };

const TRANSPORTS = (Object.keys(TRANSPORT_LABEL) as McpTransport[]).map((value) => ({ value, label: TRANSPORT_LABEL[value] }));
const AUTH: { value: McpAuthType; label: string }[] = [
  { value: "none", label: "None" },
  { value: "bearer", label: "Bearer token" },
  { value: "header", label: "Custom header" },
];

/** Add or edit a registered MCP server. Secrets (auth value, env values) are write-only: saved ones are never shown. */
export default function ServerDialog({ existing, onClose, onSaved }: { existing: McpServer | null; onClose: () => void; onSaved: (s: McpServer) => void }) {
  const [name, setName] = useState(existing?.name ?? "");
  const [description, setDescription] = useState(existing?.description ?? "");
  const [transport, setTransport] = useState<McpTransport>(existing?.transport ?? "http");
  const [url, setUrl] = useState(existing?.url ?? "");
  const [command, setCommand] = useState(existing?.command ?? "");
  const [args, setArgs] = useState((existing?.args ?? []).join("\n"));
  const [env, setEnv] = useState<EnvRow[]>((existing?.env_keys ?? []).map((key) => ({ key, value: "", existing: true })));
  const [removedEnv, setRemovedEnv] = useState<string[]>([]);
  const [authType, setAuthType] = useState<McpAuthType>(existing?.auth_type ?? "none");
  const [headerName, setHeaderName] = useState(existing?.auth_header_name ?? "");
  const [secret, setSecret] = useState("");
  const [enabled, setEnabled] = useState(existing?.enabled ?? true);
  const [busy, setBusy] = useState(false);
  const inflight = useRef(false);

  const remote = transport !== "stdio";
  const savedSecret = !!existing?.has_secret && existing.auth_type === authType;
  const valid = !!name.trim() && (remote ? !!url.trim() : !!command.trim()) && (authType !== "header" || !!headerName.trim()) && (authType === "none" || savedSecret || !!secret);

  function setRow(i: number, patch: Partial<EnvRow>) { setEnv((rows) => rows.map((r, j) => (j === i ? { ...r, ...patch } : r))); }
  function dropRow(i: number) {
    const row = env[i];
    if (row.existing) setRemovedEnv((r) => [...r, row.key]);
    setEnv((rows) => rows.filter((_, j) => j !== i));
  }

  async function save() {
    if (inflight.current) return;
    inflight.current = true;
    setBusy(true);
    const body: Record<string, unknown> = { name: name.trim(), description: description.trim(), transport, enabled, auth_type: remote ? authType : "none" };
    if (remote) {
      body.url = url.trim();
      if (authType === "header") body.auth_header_name = headerName.trim();
      if (authType !== "none" && secret) body.auth_value = secret;
    } else {
      body.command = command.trim();
      body.args = args.split("\n").map((a) => a.trim()).filter(Boolean);
      const envBody: Record<string, string | null> = {};
      for (const k of removedEnv) envBody[k] = null;
      for (const r of env) if (r.key.trim() && (r.value || !r.existing)) envBody[r.key.trim()] = r.value;
      if (Object.keys(envBody).length > 0 || !existing) body.env = envBody;
    }
    try {
      const s = existing
        ? await api<McpServer>(`/api/mcp/servers/${existing.id}`, { method: "PATCH", body: JSON.stringify(body) })
        : await api<McpServer>("/api/mcp/servers", { method: "POST", body: JSON.stringify(body) });
      toast.success(existing ? `Saved ${s.name}` : `Added ${s.name}`);
      onSaved(s);
    } catch (e) { toast.error(e); setBusy(false); inflight.current = false; }
  }

  return (
    <Dialog title={existing ? `Edit ${existing.name}` : "Add MCP server"} width={640} onClose={() => { if (!busy) onClose(); }}
      description={existing ? undefined : "The server is contacted when you save, so its tools are listed right away."}
      footer={<><Button onClick={onClose} disabled={busy}>Cancel</Button><Button variant="primary" disabled={!valid} loading={busy} onClick={save}>{existing ? "Save" : "Add server"}</Button></>}>
      <div className="space-y-4">
        <div className="grid grid-cols-2 gap-4">
          <Field label="Name" hint="Shown in agent tool names, so keep it short."><Input value={name} onChange={(e) => setName(e.target.value)} placeholder="github" wrapperClassName="w-full" /></Field>
          <Field label="Transport">
            <Select className="w-full" value={transport} onChange={setTransport} options={TRANSPORTS} aria-label="Transport" />
          </Field>
        </div>
        <Field label="Description"><Input value={description} onChange={(e) => setDescription(e.target.value)} placeholder="What this server is for" wrapperClassName="w-full" /></Field>

        {remote ? (
          <>
            <Field label="URL"><Input value={url} onChange={(e) => setUrl(e.target.value)} placeholder="https://example.com/mcp" wrapperClassName="w-full" className="mono" /></Field>
            <div className="grid grid-cols-2 gap-4">
              <Field label="Authentication">
                <Select className="w-full" value={authType} onChange={setAuthType} options={AUTH} aria-label="Authentication" />
              </Field>
              {authType === "header" && (
                <Field label="Header name"><Input value={headerName} onChange={(e) => setHeaderName(e.target.value)} placeholder="X-API-Key" wrapperClassName="w-full" /></Field>
              )}
            </div>
            {authType !== "none" && (
              <Field label={authType === "bearer" ? "Token" : "Header value"}
                hint={savedSecret ? "Saved. Leave blank to keep the stored value." : authType === "bearer" ? "Sent as Authorization: Bearer <token>. Stored on the server and never shown again." : "Use this for API keys or OAuth access tokens. Stored on the server and never shown again."}>
                <Input type="password" autoComplete="off" value={secret} onChange={(e) => setSecret(e.target.value)} placeholder={savedSecret ? "Saved" : ""} wrapperClassName="w-full" />
              </Field>
            )}
          </>
        ) : (
          <>
            <Field label="Command"><Input value={command} onChange={(e) => setCommand(e.target.value)} placeholder="npx" wrapperClassName="w-full" className="mono" /></Field>
            <Field label="Arguments" hint="One argument per line.">
              <TextArea value={args} onChange={(e) => setArgs(e.target.value)} rows={3} placeholder={"-y\n@modelcontextprotocol/server-filesystem\n/tmp"} className="mono text-[12px]" />
            </Field>
            <div>
              <div className="mb-1 font-semibold">Environment variables</div>
              <div className="space-y-2">
                {env.map((r, i) => (
                  <div key={i} className="flex items-center gap-2">
                    <Input value={r.key} disabled={r.existing} onChange={(e) => setRow(i, { key: e.target.value })} placeholder="NAME" wrapperClassName="w-[40%]" className="mono" aria-label="Variable name" />
                    <Input type="password" autoComplete="off" value={r.value} onChange={(e) => setRow(i, { value: e.target.value })} placeholder={r.existing ? "Saved, leave blank to keep" : "value"} wrapperClassName="flex-1" aria-label={`Value for ${r.key || "variable"}`} />
                    <IconButton label="Remove variable" size="sm" icon={<X />} onClick={() => dropRow(i)} />
                  </div>
                ))}
                <Button size="sm" icon={<Plus />} onClick={() => setEnv((rows) => [...rows, { key: "", value: "", existing: false }])}>Add variable</Button>
              </div>
              <div className="mt-1 text-[12px] text-[var(--muted)]">Values are stored on the server and never shown again.</div>
            </div>
          </>
        )}

        <div className="flex items-center gap-3">
          <span className="font-semibold">Enabled</span>
          <Toggle checked={enabled} onChange={setEnabled} label="Enabled" />
        </div>
      </div>
    </Dialog>
  );
}
