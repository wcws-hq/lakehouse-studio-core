// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Pencil, Plus, Trash2, UserCog } from "lucide-react";
import { useState } from "react";
import { api } from "@/app/lib";
import { ConfirmDialog, ErrorBanner, fmtTime } from "@/components/admin/ui";
import { Toolbar } from "@/components/admin/SettingsShell";
import { PersonPick } from "@/components/directory/PersonSelect";
import type { DirectoryEntry } from "@/components/directory/directory";
import { Badge, Button, Dialog, EmptyState, Field, IconButton, Select, Table, toast, type Column } from "@/components/shell";
import LimitInput, { type LimitValue } from "./LimitInput";
import { fmtLimit, type KindInfo, type Limits, type Override, type QuotaConfig } from "./types";

type Mode = "inherit" | "unlimited" | "limit";
type Row = { mode: Mode; value: LimitValue };

const MODES: { value: Mode; label: string }[] = [
  { value: "inherit", label: "Follow the default" },
  { value: "unlimited", label: "No limit for this person" },
  { value: "limit", label: "Own limit" },
];

function OverrideDialog({ kinds, existing, taken, onClose, onSaved }: { kinds: KindInfo[]; existing: Override | null; taken: string[]; onClose: () => void; onSaved: () => void }) {
  const [picked, setPicked] = useState<DirectoryEntry | null>(null);
  const person = existing?.principal_id ?? (picked && !taken.includes(picked.id) ? picked.id : "");
  const [rows, setRows] = useState<Record<string, Row>>(() => Object.fromEntries(kinds.map((k) => {
    const v = existing?.limits[k.id];
    return [k.id, v === undefined ? { mode: "inherit", value: null } : v === null ? { mode: "unlimited", value: null } : { mode: "limit", value: v }];
  })));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const chosen = kinds.filter((k) => rows[k.id].mode !== "inherit");
  const badLimit = chosen.some((k) => rows[k.id].mode === "limit" && !rows[k.id].value);

  async function save() {
    setBusy(true);
    setError(null);
    const limits: Limits = Object.fromEntries(chosen.map((k) => [k.id, rows[k.id].mode === "unlimited" ? null : (rows[k.id].value as number)]));
    try {
      await api(`/api/quotas/users/${encodeURIComponent(person)}`, { method: "PUT", body: JSON.stringify({ limits }), quiet: true });
      toast.success("Override saved");
      onSaved();
      onClose();
    } catch (e) {
      setError(e instanceof Error ? e.message : "The override could not be saved");
      setBusy(false);
    }
  }

  return (
    <Dialog title={existing ? `Limits for ${existing.username}` : "Add a per-user override"} width={720} onClose={onClose}
      footer={<><Button onClick={onClose}>Cancel</Button><Button variant="primary" loading={busy} disabled={!person || chosen.length === 0 || badLimit} onClick={() => void save()}>Save override</Button></>}>
      <div className="grid gap-4">
        {error && <ErrorBanner>{error}</ErrorBanner>}
        {!existing && (
          <Field label="Person" required error={picked && !person ? "This person already has an override. Edit it from the list." : undefined}>
            <PersonPick value={picked} onChange={setPicked} label="Person" />
          </Field>
        )}
        <p className="leading-5 text-[var(--muted)]">
          An override replaces the default for the quotas you change. &quot;No limit for this person&quot; lifts their personal limit only; a workspace limit still counts them.
        </p>
        <div className="grid gap-3">
          {kinds.map((k) => (
            <div key={k.id} className="grid grid-cols-[1fr_200px_auto] items-center gap-3">
              <span className="font-semibold">{k.label}</span>
              <Select aria-label={`${k.label}, mode`} value={rows[k.id].mode} options={MODES}
                onChange={(m) => setRows((r) => ({ ...r, [k.id]: { mode: m, value: m === "limit" ? r[k.id].value : null } }))} />
              {rows[k.id].mode === "limit"
                ? <LimitInput unit={k.unit} label={`${k.label}, own limit`} value={rows[k.id].value ?? null} onChange={(v) => setRows((r) => ({ ...r, [k.id]: { mode: "limit", value: v } }))} />
                : <span />}
            </div>
          ))}
        </div>
      </div>
    </Dialog>
  );
}

/** People whose limits differ from the default. */
export default function OverridesTab({ config, onChanged }: { config: QuotaConfig; onChanged: () => void }) {
  const kinds = config.kinds.filter((k) => k.scopes.includes("user"));
  const [editing, setEditing] = useState<Override | "new" | null>(null);
  const [removing, setRemoving] = useState<Override | null>(null);

  const columns: Column<Override>[] = [
    { key: "person", header: "Person", width: "22%", cell: (o) => <span className="block truncate font-semibold" title={o.username}>{o.username}</span> },
    { key: "limits", header: "Limits that differ from the default", cell: (o) => (
      <span className="flex items-center gap-1.5 overflow-hidden">
        {kinds.filter((k) => k.id in o.limits).map((k) => (
          <Badge key={k.id} tone="info" className="shrink-0">{k.label}: {fmtLimit(k.unit, o.limits[k.id], "No limit")}</Badge>
        ))}
      </span>
    ) },
    { key: "changed", header: "Changed", width: "230px", cell: (o) => <span className="block truncate text-[var(--muted)]">{o.updated_at ? fmtTime(o.updated_at) : "-"}{o.updated_by ? ` by ${o.updated_by}` : ""}</span> },
    { key: "actions", className: "sticky right-0 bg-[var(--bg)] shadow-[-14px_0_12px_-8px_var(--bg)]", header: <span className="sr-only">Actions</span>, width: "72px", align: "right", cell: (o) => (
      <span className="inline-flex items-center justify-end gap-0.5">
        <IconButton size="sm" label={`Edit the override of ${o.username}`} icon={<Pencil />} onClick={() => setEditing(o)} />
        <IconButton size="sm" label={`Remove the override of ${o.username}`} icon={<Trash2 />} onClick={() => setRemoving(o)} />
      </span>
    ) },
  ];

  return (
    <div>
      <Toolbar right={<Button variant="primary" icon={<Plus />} onClick={() => setEditing("new")}>Add override</Button>}>
        <span className="text-[13px] font-semibold">{config.overrides.length} {config.overrides.length === 1 ? "person" : "people"} with their own limits</span>
      </Toolbar>
      <Table className="[&_table]:min-w-[760px]" columns={columns} rows={config.overrides} rowKey={(o) => o.principal_id}
        empty={<EmptyState compact art="list" title="Everyone follows the default limits"
          description="Add an override to give one person a higher or lower limit, or to lift their personal limit."
          action={<Button icon={<UserCog />} onClick={() => setEditing("new")}>Add an override</Button>} />} />
      {editing && <OverrideDialog kinds={kinds} existing={editing === "new" ? null : editing} taken={config.overrides.map((o) => o.principal_id)} onClose={() => setEditing(null)} onSaved={onChanged} />}
      {removing && (
        <ConfirmDialog title={`Remove the override for ${removing.username}?`} confirmLabel="Remove override" danger onClose={() => setRemoving(null)}
          body="They will follow the default limits again."
          onConfirm={async () => { await api(`/api/quotas/users/${encodeURIComponent(removing.principal_id)}`, { method: "DELETE" }); toast.success("Override removed"); onChanged(); }} />
      )}
    </div>
  );
}
