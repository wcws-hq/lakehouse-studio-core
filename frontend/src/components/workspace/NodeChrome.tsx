// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useState, type ReactNode } from "react";
import { History, Save, Trash2, X } from "lucide-react";
import { api } from "@/app/lib";
import { Badge, Button, EmptyState, IconButton, IconTile, Input, Skeleton, cx, toast } from "@/components/shell";
import { ErrorBanner, errorMessage, formatDate } from "./ui";
import { ConfirmDialog } from "./BrowserDialogs";
import type { Crumb, VersionInfo, WsNode } from "./types";

export type OpenNode = WsNode & { breadcrumb: Crumb[] };

/** Version history side panel for any content node. `preview` renders a read-only view of a saved version. */
export function VersionPanel<C>({ nodeId, onClose, onRestore, preview, beforeSnapshot }: {
  nodeId: string; onClose: () => void; onRestore: (content: C, updatedAt: number) => void; preview: (content: C) => ReactNode; beforeSnapshot: () => Promise<void>;
}) {
  const [versions, setVersions] = useState<VersionInfo[] | null>(null);
  const [selected, setSelected] = useState<{ id: number; content: C } | null>(null);
  const [label, setLabel] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [confirm, setConfirm] = useState<"clear" | "delete" | null>(null);

  const load = async () => {
    try { setVersions((await api<{ versions: VersionInfo[] }>(`/api/workspace/nodes/${nodeId}/versions`)).versions); setError(null); }
    catch (e) { setError(errorMessage(e)); }
  };
  useEffect(() => {
    // initial fetch of the version list
    // eslint-disable-next-line react-hooks/set-state-in-effect
    load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [nodeId]);

  const run = async (fn: () => Promise<void>) => {
    setBusy(true);
    try { await fn(); } catch (e) { toast.error(e); } finally { setBusy(false); }
  };

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <div className="flex h-12 shrink-0 items-center gap-2 border-b border-[var(--divider)] px-3">
        <IconTile icon={<History />} hue="violet" size="sm" />
        <h2 className="flex-1 text-[13px] font-semibold">Version history</h2>
        <Button variant="link" disabled={busy || !versions?.length} onClick={() => setConfirm("clear")}>Clear history</Button>
        <IconButton label="Close version history" icon={<X />} size="sm" onClick={onClose} />
      </div>
      <div className="flex gap-2 border-b border-[var(--divider)] p-3">
        <Input value={label} onChange={(e) => setLabel(e.target.value)} placeholder="Label (optional)" aria-label="Version label" wrapperClassName="min-w-0 flex-1" />
        <Button disabled={busy} icon={<Save />} onClick={() => run(async () => {
          await beforeSnapshot();
          await api(`/api/workspace/nodes/${nodeId}/versions`, { method: "POST", body: JSON.stringify({ label }) });
          setLabel("");
          toast.success("Version saved");
          await load();
        })}>Save</Button>
      </div>
      <div className="min-h-0 flex-1 overflow-auto px-2 py-2">
        {error && <div className="p-1"><ErrorBanner message={error} onDismiss={() => setError(null)} /></div>}
        {versions === null && !error && <div className="flex flex-col gap-2 p-1">{[0, 1, 2, 3].map((i) => <Skeleton key={i} className="h-11" />)}</div>}
        {versions?.length === 0 && <EmptyState compact art="list" title="No versions yet" description="Versions are saved automatically every few minutes while you edit, or save one manually." />}
        {versions?.map((v) => (
          <button key={v.id} type="button" disabled={busy}
            onClick={() => run(async () => setSelected({ id: v.id, content: (await api<{ content: C }>(`/api/workspace/nodes/${nodeId}/versions/${v.id}`)).content }))}
            className={cx("mb-1 flex w-full items-start gap-2.5 rounded-lg px-2.5 py-2 text-left hover:bg-[var(--hover)]", selected?.id === v.id && "bg-[var(--selected)]")}>
            <span aria-hidden className={cx("mt-1.5 size-2 shrink-0 rounded-full", v.label ? "bg-[var(--accent-2)] shadow-[0_0_8px_var(--accent-2)]" : "bg-[var(--faint)]")} />
            <span className="min-w-0 flex-1">
              <span className="block">{formatDate(v.created_at)}</span>
              <span className="mt-0.5 flex items-center gap-1.5 text-[12px] text-[var(--muted)]">
                {v.label ? <Badge tone="violet">{v.label}</Badge> : "Autosaved"}<span className="tnum">{(v.size / 1024).toFixed(1)} KB</span>
              </span>
            </span>
          </button>
        ))}
      </div>
      {selected && (
        <div className="flex max-h-[45%] flex-col border-t border-[var(--divider)] bg-[var(--surface-1)]">
          <div className="min-h-0 flex-1 overflow-auto p-3 text-[12px]">{preview(selected.content)}</div>
          <div className="flex justify-end gap-2 border-t border-[var(--divider)] p-3">
            <Button icon={<Trash2 />} disabled={busy} onClick={() => setConfirm("delete")}>Delete</Button>
            <Button onClick={() => setSelected(null)}>Close preview</Button>
            <Button variant="primary" disabled={busy} onClick={() => run(async () => {
              await beforeSnapshot();
              const r = await api<{ content: C; updated_at: number }>(`/api/workspace/nodes/${nodeId}/versions/${selected.id}/restore`, { method: "POST" });
              setSelected(null);
              onRestore(r.content, r.updated_at);
              toast.success("Version restored");
              await load();
            })}>Restore this version</Button>
          </div>
        </div>
      )}
      {confirm === "clear" && (
        <ConfirmDialog title="Clear version history" action="Yes, clear" danger onClose={() => setConfirm(null)}
          onConfirm={() => run(async () => { await api(`/api/workspace/nodes/${nodeId}/versions`, { method: "DELETE" }); setSelected(null); toast.success("Version history cleared"); await load(); })}>
          The whole version history is deleted and cannot be recovered. The current content stays.
        </ConfirmDialog>
      )}
      {confirm === "delete" && selected && (
        <ConfirmDialog title="Delete version" action="Yes, erase" danger onClose={() => setConfirm(null)}
          onConfirm={() => run(async () => { await api(`/api/workspace/nodes/${nodeId}/versions/${selected.id}`, { method: "DELETE" }); setSelected(null); toast.success("Version deleted"); await load(); })}>
          This version is removed from the history and cannot be recovered.
        </ConfirmDialog>
      )}
    </div>
  );
}
