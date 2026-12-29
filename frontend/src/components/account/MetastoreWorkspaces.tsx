// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { Building2 } from "lucide-react";
import { Check, ConfirmDialog } from "@/components/admin/ui";
import { Badge, EmptyState, IconTile, toast } from "@/components/shell";
import { attachWorkspace, detachWorkspace, type AvailableWorkspace, type MetastoreDetail } from "./MetastoreApi";

/**
 * Which workspaces use this metastore. A workspace uses one metastore at a time; attaching switches its Unity Catalog engine to this
 * server within a couple of seconds, detaching returns it to its own local server (the data stays in the metastore).
 */
export function MetastoreWorkspaces({ metastore: m, onChanged }: { metastore: MetastoreDetail; onChanged: () => void }) {
  const [busy, setBusy] = useState<string | null>(null);
  const [detaching, setDetaching] = useState<AvailableWorkspace | null>(null);

  async function attach(w: AvailableWorkspace) {
    setBusy(w.slug);
    try {
      await attachWorkspace(m.id, w.slug);
      toast.success(`${w.name} now uses ${m.name}`);
      onChanged();
    } catch (e) {
      toast.error(e);
    } finally {
      setBusy(null);
    }
  }

  return (
    <div className="max-w-[900px]">
      <p className="mb-4 text-[var(--muted)]">
        Attached workspaces see the same catalogs, tables and permissions. In each of them the Unity Catalog engine reads and writes this metastore instead of the workspace&apos;s own server.
        A workspace can use only one metastore.
      </p>
      {m.available_workspaces.length === 0 ? <EmptyState compact art="folder" title="There are no workspaces yet" description="Create a workspace first, then attach it here." /> : (
        <ul className="overflow-hidden rounded-lg border border-[var(--line)] bg-[var(--panel)]">
          {m.available_workspaces.map((w) => {
            const elsewhere = !w.attached && w.other_metastore !== null;
            return (
              <li key={w.slug} className="flex items-center gap-3 border-b border-[var(--divider)] px-4 py-3 last:border-b-0">
                <IconTile icon={<Building2 />} hue={w.attached ? "emerald" : "blue"} />
                <Check checked={w.attached} disabled={busy !== null || elsewhere}
                  onChange={(on) => { if (on) void attach(w); else setDetaching(w); }}>
                  <span className="font-medium">{w.name}</span> <span className="mono text-[12px] text-[var(--muted)]">{w.slug}</span>
                </Check>
                <span className="ml-auto flex items-center gap-2">
                  {elsewhere && <span className="text-[var(--muted)]">Uses {w.other_metastore}. Detach it there first.</span>}
                  {w.attached && <Badge tone="ok" dot>Attached</Badge>}
                </span>
              </li>
            );
          })}
        </ul>
      )}
      {detaching && (
        <ConfirmDialog title={`Detach ${detaching.name}`} confirmLabel="Detach workspace" danger onClose={() => setDetaching(null)}
          body={<>Workspace <strong>{detaching.name}</strong> will stop seeing the catalogs and tables of <strong>{m.name}</strong> and goes back to its own Unity Catalog server. Nothing is deleted from the metastore.</>}
          onConfirm={async () => {
            await detachWorkspace(m.id, detaching.slug);
            toast.success(`${detaching.name} detached from ${m.name}`);
            onChanged();
          }} />
      )}
    </div>
  );
}
