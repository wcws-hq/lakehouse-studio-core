// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { Package, Plus, Trash2 } from "lucide-react";
import { api } from "@/app/lib";
import { formatDate } from "@/components/workspace/ui";
import { Badge, Button, Dialog, EmptyState, Field, IconButton, IconTile, Input, Table, toast, type Column } from "@/components/shell";
import { ConfirmDialog, useFeatureStoreBlock } from "../ui";
import { FEATURE_NAME_RE, NAME_RULE_HINT, type FService, type FView } from "./shared";

/** Per selected view: null means every feature, otherwise the chosen subset. */
type Pick = Record<string, string[] | null>;

const BOX = "size-4 accent-[var(--accent)]";

function CreateServiceDialog({ views, onClose, onCreated }: { views: FView[]; onClose: () => void; onCreated: () => void }) {
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [pick, setPick] = useState<Pick>({});
  const [busy, setBusy] = useState(false);

  const chosen = Object.keys(pick);
  const invalid = chosen.length === 0 || chosen.some((v) => pick[v] !== null && pick[v]!.length === 0);
  const nameBad = name !== "" && !FEATURE_NAME_RE.test(name.trim());

  function toggleView(v: FView, on: boolean) {
    const next = { ...pick };
    if (on) next[v.name] = null; else delete next[v.name];
    setPick(next);
  }
  function setSubset(v: FView, subset: string[] | null) { setPick({ ...pick, [v.name]: subset }); }

  async function submit() {
    setBusy(true);
    try {
      const features = chosen.map((v) => ({ view: v, features: pick[v] ?? [] }));
      await api("/api/features/services", { method: "POST", body: JSON.stringify({ name: name.trim(), features, description: description.trim() || null }) });
      toast.success("Feature service created");
      onCreated();
    } catch (err) { toast.error(err); setBusy(false); }
  }

  return (
    <Dialog title="Create feature service" description="A service groups features from several views under one name for lookups." width={600} onClose={() => { if (!busy) onClose(); }}
      footer={<>
        <Button onClick={onClose} disabled={busy}>Cancel</Button>
        <Button variant="primary" onClick={submit} loading={busy} disabled={!name.trim() || invalid || nameBad}>{busy ? "Applying, this takes a few seconds" : "Create"}</Button>
      </>}>
      <div className="space-y-3 pb-2">
        <Field label="Name" hint={NAME_RULE_HINT} error={nameBad ? NAME_RULE_HINT : undefined}><Input value={name} onChange={(e) => setName(e.target.value)} placeholder="orders_svc" autoFocus maxLength={63} invalid={nameBad} wrapperClassName="w-full" /></Field>
        <Field label="Description"><Input value={description} onChange={(e) => setDescription(e.target.value)} maxLength={500} wrapperClassName="w-full" /></Field>
        <div>
          <div className="mb-1 font-medium">Feature views</div>
          {views.length === 0 && <div className="text-[var(--muted)]">Create a feature view first.</div>}
          <div className="space-y-2">
            {views.map((v) => {
              const sel = v.name in pick;
              const subset = pick[v.name];
              return (
                <div key={v.name} className={`rounded-lg border px-3 py-2 transition-colors ${sel ? "border-[var(--accent-line)] bg-[var(--accent-bg)]" : "border-[var(--line)] bg-[var(--surface-1)]"}`}>
                  <label className="flex cursor-pointer items-center gap-2 font-medium">
                    <input type="checkbox" className={BOX} checked={sel} onChange={(e) => toggleView(v, e.target.checked)} />{v.name}
                  </label>
                  {sel && (
                    <div className="mt-2 pl-6">
                      <label className="mr-4 inline-flex cursor-pointer items-center gap-1.5"><input type="radio" className={BOX} checked={subset === null} onChange={() => setSubset(v, null)} />All features</label>
                      <label className="inline-flex cursor-pointer items-center gap-1.5"><input type="radio" className={BOX} checked={subset !== null} onChange={() => setSubset(v, v.feature_columns.slice())} />Subset</label>
                      {subset !== null && (
                        <div className="mt-1 flex flex-wrap gap-x-4 gap-y-1">
                          {v.feature_columns.map((f) => (
                            <label key={f} className="inline-flex cursor-pointer items-center gap-1.5">
                              <input type="checkbox" className={BOX} checked={subset.includes(f)} onChange={(e) => setSubset(v, e.target.checked ? [...subset, f] : subset.filter((x) => x !== f))} />{f}
                            </label>
                          ))}
                          {subset.length === 0 && <span className="text-[12px] text-[var(--err)]">Pick at least one feature</span>}
                        </div>
                      )}
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        </div>
      </div>
    </Dialog>
  );
}

export function ServicesTab({ services, views, reload }: { services: FService[]; views: FView[]; reload: () => void }) {
  const [creating, setCreating] = useState(false);
  const blocked = useFeatureStoreBlock(); // creating and deleting a service re-apply the Feast repository: refused (403) without code.execute and catalog.write, and to a read-only role
  const canChange = blocked === undefined;
  const [deleting, setDeleting] = useState<FService | null>(null);
  const columns: Column<FService>[] = [
    {
      key: "name", header: "Name", width: "26%",
      cell: (s) => (
        <span className="flex min-w-0 items-center gap-2.5" title={s.description ?? undefined}>
          <IconTile icon={<Package />} hue="amber" size="sm" /><span className="truncate font-medium">{s.name}</span>{s.description && <span className="truncate text-[var(--muted)]">{s.description}</span>}
        </span>
      ),
    },
    {
      key: "features", header: "Features",
      cell: (s) => (
        <div className="flex gap-1 overflow-hidden">
          {s.features.flatMap((r) => (r.features.length === 0
            ? [<Badge key={r.view} tone="info">{r.view} (all)</Badge>]
            : r.features.map((f) => <Badge key={`${r.view}:${f}`}>{r.view}:{f}</Badge>)))}
        </div>
      ),
    },
    { key: "created", header: "Created", width: "180px", cell: (s) => formatDate(s.created_at) },
    { key: "actions", header: <span className="sr-only">Actions</span>, width: "48px", align: "right", cell: (s) => <IconButton label={blocked ?? `Delete ${s.name}`} icon={<Trash2 />} size="sm" disabled={!canChange} onClick={() => setDeleting(s)} className="hover:text-[var(--err)]" /> },
  ];
  return (
    <div>
      <div className="mb-4 flex justify-end"><Button variant="primary" icon={<Plus />} disabled={!canChange} title={blocked} onClick={() => setCreating(true)}>Create service</Button></div>
      <Table columns={columns} rows={services} rowKey={(s) => s.name}
        empty={<EmptyState art="list" title="No feature services yet"
          description="A service groups features from several views under one name for lookups."
          action={<Button variant="primary" icon={<Plus />} disabled={!canChange} title={blocked} onClick={() => setCreating(true)}>Create service</Button>} />} />
      {creating && <CreateServiceDialog views={views} onClose={() => setCreating(false)} onCreated={() => { setCreating(false); reload(); }} />}
      {deleting && (
        <ConfirmDialog title="Delete feature service?" confirmLabel="Delete" onCancel={() => setDeleting(null)}
          message={<>This removes <b className="text-[var(--text)]">{deleting.name}</b> and re-applies the repository.</>}
          onConfirm={async () => { await api(`/api/features/services/${encodeURIComponent(deleting.name)}`, { method: "DELETE" }); toast.success("Feature service deleted"); setDeleting(null); reload(); }} />
      )}
    </div>
  );
}
