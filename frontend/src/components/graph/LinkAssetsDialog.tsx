// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Check } from "lucide-react";
import { useEffect, useState } from "react";
import { api } from "@/app/lib";
import { Button, Dialog, EmptyState, IconTile, SearchInput, Spinner, cx, toast } from "@/components/shell";
import { styleOf } from "./kinds";
import type { GraphNode, SearchResult } from "./types";

/** Search assets and attach the selected ones to a term. `linked` ids are shown as already linked. */
export default function LinkAssetsDialog({ termId, linked, onClose, onLinked }: { termId: string; linked: Set<string>; onClose: () => void; onLinked: () => void }) {
  const [q, setQ] = useState("");
  const [items, setItems] = useState<GraphNode[] | null>(null);
  const [picked, setPicked] = useState<Map<string, GraphNode>>(new Map());
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    let live = true;
    const t = setTimeout(() => {
      api<SearchResult>(`/api/graph/search?q=${encodeURIComponent(q)}&kinds=table,view,column,dashboard,notebook,query,vyx,dbt_model,feature_view,model,vector_index&limit=30`)
        .then((r) => { if (live) setItems(r.items); }).catch(() => { if (live) setItems([]); });
    }, 250);
    return () => { live = false; clearTimeout(t); };
  }, [q]);

  const toggle = (n: GraphNode) => setPicked((p) => { const m = new Map(p); if (m.has(n.id)) m.delete(n.id); else m.set(n.id, n); return m; });

  async function save() {
    setBusy(true);
    try {
      await api(`/api/graph/glossary/${termId}/links`, { method: "PUT", body: JSON.stringify({ asset_ids: [...picked.keys()] }) });
      toast.success(`Linked ${picked.size} ${picked.size === 1 ? "asset" : "assets"}`);
      onLinked();
    } catch {
      setBusy(false);
    }
  }

  return (
    <Dialog title="Link assets" width={560} onClose={onClose} description="Search tables, columns, dashboards, notebooks and more. Type a column name such as customer_id to find columns."
      footer={<>
        <Button onClick={onClose}>Cancel</Button>
        <Button variant="primary" loading={busy} disabled={!picked.size} onClick={() => void save()}>{picked.size ? `Link ${picked.size} selected` : "Link"}</Button>
      </>}>
      <SearchInput aria-label="Search assets" value={q} onValueChange={setQ} placeholder="Search assets" />
      <div className="mt-3 h-[300px] overflow-auto rounded-lg border border-[var(--divider)]">
        {items === null ? <div className="flex h-full items-center justify-center"><Spinner /></div>
          : !items.length ? <EmptyState compact title="No matching assets" description="Try another name." />
          : items.map((n) => {
            const { icon: Icon, hue } = styleOf(n.kind);
            const done = linked.has(n.id);
            const on = picked.has(n.id);
            return (
              <button key={n.id} type="button" disabled={done} aria-pressed={on} aria-label={`${on ? "Deselect" : "Select"} ${n.kind_label} ${n.fqn ?? n.name}`} onClick={() => toggle(n)}
                className={cx("flex w-full cursor-pointer items-center gap-3 border-b border-[var(--divider)] px-3 py-2 text-left last:border-b-0 hover:bg-[var(--hover)] disabled:cursor-default disabled:opacity-50", on && "bg-[var(--selected)]")}>
                <IconTile icon={<Icon />} hue={hue} size="sm" />
                <span className="min-w-0 flex-1">
                  <span className="block truncate text-[13px]">{n.name}</span>
                  <span className="block truncate text-[12px] text-[var(--muted)]">{n.kind_label}{n.fqn ? ` · ${n.fqn}` : ""}</span>
                </span>
                {done ? <span className="text-[12px] text-[var(--muted)]">Linked</span> : on && <Check className="size-4 text-[var(--accent)]" />}
              </button>
            );
          })}
      </div>
    </Dialog>
  );
}
