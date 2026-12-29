// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Copy, Eye, History, KeyRound, Pencil, Plus, ShieldCheck, Trash2 } from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { api } from "@/app/lib";
import { Page } from "@/components/admin/SettingsShell";
import { Badge, Button, EmptyState, IconButton, IconTile, SearchInput, Select, Table, copyText, type Column } from "@/components/shell";
import { ObjectAccessDialog } from "@/components/rbac/ObjectAccessDialog";
import { DeleteDialog, RevealDialog, SCOPE_LABEL, SecretDialog, VersionsDialog, when, type SecretRow, type SecretScope } from "./SecretDialogs";

type Dialog = { kind: "edit"; secret: SecretRow | null } | { kind: "versions" | "access" | "reveal" | "delete"; secret: SecretRow };

const ACCESS_NOTE = "Administrators, and anyone you add here, can see this secret's details. CAN_READ shows the name and history, CAN_USE lets a run refer to it, CAN_MANAGE changes it. Nobody but an administrator can read the value.";

export function SecretsPage() {
  const [rows, setRows] = useState<SecretRow[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [scope, setScope] = useState<SecretScope | "all">("all");
  const [q, setQ] = useState("");
  const [perms, setPerms] = useState<string[]>([]);
  const [dialog, setDialog] = useState<Dialog | null>(null);
  const [tick, setTick] = useState(0);
  const reload = useCallback(() => setTick((t) => t + 1), []);
  const isAdmin = perms.includes("admin.manage");

  useEffect(() => {
    let live = true;
    api<{ permissions: string[] }>("/api/settings/whoami").then((r) => { if (live) setPerms(r.permissions); }).catch(() => undefined);
    return () => { live = false; };
  }, []);

  useEffect(() => {
    let live = true;
    api<{ items: SecretRow[] }>(`/api/secrets${scope === "all" ? "" : `?scope=${scope}`}`)
      .then((r) => { if (live) { setRows(r.items); setError(null); } })
      .catch((e: Error) => { if (live) setError(e.message); });
    return () => { live = false; };
  }, [scope, tick]);

  const shown = (rows ?? []).filter((s) => `${s.key} ${s.description}`.toLowerCase().includes(q.trim().toLowerCase()));

  const columns: Column<SecretRow>[] = [
    { key: "key", header: "Name", width: "24%", cell: (s) => (
      <div className="flex min-w-0 items-center gap-2.5">
        <IconTile icon={<KeyRound />} hue={s.scope === "workspace" ? "violet" : s.scope === "user" ? "cyan" : "blue"} size="sm" />
        <div className="min-w-0">
          <div className="truncate font-medium" title={s.key}>{s.key}</div>
          {s.description && <div className="truncate text-[12px] text-[var(--muted)]" title={s.description}>{s.description}</div>}
        </div>
      </div>) },
    { key: "scope", header: "Scope", width: "11%", cell: (s) => <Badge tone={s.scope === "workspace" ? "violet" : s.scope === "user" ? "cyan" : "info"}>{SCOPE_LABEL[s.scope]}</Badge> },
    { key: "value", header: "Value", width: "11%", cell: (s) => <span className="mono text-[12px] text-[var(--muted)]">{s.hint}</span> },
    { key: "version", header: "Version", width: "8%", cell: (s) => `v${s.current_version}` },
    { key: "used", header: "Last used", width: "22%", cell: (s) => (
      <div className="min-w-0">
        <div className="truncate">{when(s.last_used_at)}</div>
        {s.last_used_at && <div className="truncate text-[12px] text-[var(--muted)]">{s.last_used_by}{s.last_used_context ? `, ${s.last_used_context}` : ""}</div>}
      </div>) },
    { key: "actions", className: "sticky right-0 bg-[var(--bg)] shadow-[-14px_0_12px_-8px_var(--bg)]", header: <span className="sr-only">Actions</span>, align: "right", cell: (s) => (
      <div className="flex justify-end gap-0.5">
        <IconButton size="sm" label={`Copy reference of ${s.key}`} icon={<Copy />} onClick={() => void copyText(s.reference, "Reference")} />
        <IconButton size="sm" label={`Version history of ${s.key}`} icon={<History />} onClick={() => setDialog({ kind: "versions", secret: s })} />
        {s.scope !== "user" && s.can_manage && <IconButton size="sm" label={`Share ${s.key}`} icon={<ShieldCheck />} onClick={() => setDialog({ kind: "access", secret: s })} />}
        {s.can_manage && <IconButton size="sm" label={`Edit ${s.key}`} icon={<Pencil />} onClick={() => setDialog({ kind: "edit", secret: s })} />}
        {isAdmin && <IconButton size="sm" label={`Reveal ${s.key}`} icon={<Eye />} onClick={() => setDialog({ kind: "reveal", secret: s })} />}
        {s.can_manage && <IconButton size="sm" label={`Delete ${s.key}`} icon={<Trash2 />} onClick={() => setDialog({ kind: "delete", secret: s })} />}
      </div>) },
  ];

  return (
    <Page title="Secrets" icon={<KeyRound />} iconHue="rose"
      description="Passwords, tokens and keys that jobs, notebooks, apps, dbt, MCP servers, Git credentials and cloud connections refer to by name. Values are encrypted, never shown in the app, and replaced with [REDACTED] in run logs."
      right={perms.includes("secrets.manage") ? <Button variant="primary" icon={<Plus />} onClick={() => setDialog({ kind: "edit", secret: null })}>Create secret</Button> : undefined}>
      <div className="mb-3 flex items-center gap-2">
        <SearchInput value={q} onValueChange={setQ} placeholder="Filter secrets" />
        <Select<SecretScope | "all"> value={scope} onChange={setScope} aria-label="Scope filter" className="w-[200px]"
          options={[{ value: "all", label: "All scopes" }, { value: "workspace", label: "Workspace" }, { value: "env", label: "Environment" }, { value: "user", label: "Personal" }]} />
      </div>
      <Table className="[&_table]:min-w-[780px]" columns={columns} rows={shown} rowKey={(s) => s.id} loading={rows === null && !error} error={error}
        empty={<EmptyState compact art="list" title={q ? "No secret matches your filter" : "No secrets you can see"} description="Secrets you create, and secrets someone gave you access to, appear here. Refer to one with {{secrets/env/name}}." />} />
      {dialog?.kind === "edit" && <SecretDialog secret={dialog.secret} isAdmin={isAdmin} onClose={() => setDialog(null)} onSaved={reload} />}
      {dialog?.kind === "versions" && <VersionsDialog secret={dialog.secret} onClose={() => setDialog(null)} onChanged={reload} />}
      {dialog?.kind === "access" && <ObjectAccessDialog open kind="secret" objectId={dialog.secret.id} title={dialog.secret.key} extra={<p className="text-[var(--muted)]">{ACCESS_NOTE}</p>} onClose={() => { setDialog(null); reload(); }} />}
      {dialog?.kind === "reveal" && <RevealDialog secret={dialog.secret} onClose={() => { setDialog(null); reload(); }} />}
      {dialog?.kind === "delete" && <DeleteDialog secret={dialog.secret} onClose={() => setDialog(null)} onDeleted={reload} />}
    </Page>
  );
}
