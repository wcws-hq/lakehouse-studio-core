// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useMemo, useState } from "react";
import { Boxes } from "lucide-react";
import { api } from "@/app/lib";
import { Button, toast } from "@/components/shell";
import { ResourceEditor, fromStored, resourceEnvName, toPayload, type DraftResource } from "./ResourceEditor";
import { isActive, type AppInfo } from "./types";

const signature = (rows: DraftResource[]) => JSON.stringify(rows.map((r) => [r.key, r.type, r.resource_id, r.permission]));

export function ResourcesTab({ app, onSaved, onRestart }: { app: AppInfo; onSaved: () => void; onRestart?: () => void }) {
  const storedJson = JSON.stringify(app.resources); // the app is re-fetched every few seconds; keep row identities while nothing changed
  const stored = useMemo(() => fromStored(JSON.parse(storedJson)), [storedJson]);
  const [rows, setRows] = useState<DraftResource[] | null>(null);
  const [showInvalid, setShowInvalid] = useState(false);
  const [saving, setSaving] = useState(false);

  const current = rows ?? stored;
  // A saved resource always has a permission, a new row gets the first allowed one on save, so any edit shows up as a difference.
  const dirty = rows !== null && signature(rows) !== signature(stored);

  async function save() {
    if (current.some((r) => !r.resource_id)) { setShowInvalid(true); return; }
    setSaving(true);
    try {
      await api(`/api/apps/${app.id}/resources`, { method: "PUT", body: JSON.stringify({ resources: toPayload(current) }) });
      setRows(null);
      onSaved();
      toast.success("Resources saved", {
        description: isActive(app) ? "Restart the app to apply the changes." : "They apply the next time the app starts.",
        action: isActive(app) && onRestart ? { label: "Restart app", onClick: onRestart } : undefined,
      });
    } catch (e) {
      toast.error(e);
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="max-w-3xl">
      <section className="rounded-xl border border-[var(--line)] bg-[var(--panel)] p-5 shadow-[var(--shadow-card)]">
        <h3 className="flex items-center gap-2 text-[16px] font-semibold leading-6"><Boxes size={16} className="text-[var(--accent-3)]" />App resources</h3>
        <p className="mb-4 mt-1 text-[var(--muted)]">
          Objects this app uses. When the app starts, each resource is available as an environment variable named after its key
          (for example <span className="mono text-[12px]">{resourceEnvName("sql-warehouse")}</span>). An app with a SQL warehouse runs its queries on that warehouse.
        </p>
        <ResourceEditor rows={current} onChange={setRows} showInvalid={showInvalid} />
        <div className="mt-4 flex items-center gap-2">
          <Button variant="primary" onClick={save} loading={saving} disabled={!dirty}>Save</Button>
          {dirty && <Button onClick={() => { setRows(null); setShowInvalid(false); }}>Discard changes</Button>}
        </div>
      </section>
    </div>
  );
}
