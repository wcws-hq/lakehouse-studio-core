// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Check, X } from "lucide-react";
import Link from "next/link";
import { useEffect, useState } from "react";
import { api } from "@/app/lib";
import { Badge, Button, IconTile, toast } from "@/components/shell";
import { styleOf } from "./kinds";
import type { TermSuggestion } from "./types";

/** Assets the graph thinks match the term. Writers can accept (link) or dismiss each one. */
export default function TermSuggestions({ termId, rev, canWrite, onChanged }: { termId: string; rev: number; canWrite: boolean; onChanged: () => void }) {
  const [items, setItems] = useState<TermSuggestion[] | null>(null);

  useEffect(() => {
    let live = true;
    api<{ items: TermSuggestion[] }>(`/api/graph/glossary/${termId}/suggestions`, { quiet: true }).then((r) => { if (live) setItems(r.items); }).catch(() => { if (live) setItems([]); });
    return () => { live = false; };
  }, [termId, rev]);

  async function accept(id: string) {
    try {
      await api(`/api/graph/glossary/${termId}/links`, { method: "PUT", body: JSON.stringify({ asset_ids: [id] }) });
      toast.success("Asset linked");
      onChanged();
    } catch { /* shown by api() */ }
  }

  async function dismiss(id: string) {
    try {
      await api(`/api/graph/glossary/${termId}/dismiss`, { method: "POST", body: JSON.stringify({ asset_id: id }) });
      onChanged();
    } catch { /* shown by api() */ }
  }

  if (!items?.length) return null;
  return (
    <section aria-label="Suggested links">
      <h3 className="mb-2 text-[13px] font-semibold">Suggested links</h3>
      <ul className="divide-y divide-[var(--divider)] rounded-lg border border-[var(--divider)]">
        {items.map(({ node, score, reason }) => {
          const { icon: Icon, hue } = styleOf(node.kind);
          return (
            <li key={node.id} className="flex items-center gap-3 px-3 py-2">
              <IconTile icon={<Icon />} hue={hue} size="sm" />
              <div className="min-w-0 flex-1">
                {node.href ? <Link href={node.href} className="block truncate text-[13px] hover:underline">{node.name}</Link> : <span className="block truncate text-[13px]">{node.name}</span>}
                <span className="block truncate text-[12px] text-[var(--muted)]">{node.kind_label}{node.fqn ? ` · ${node.fqn}` : ""} · {reason}</span>
              </div>
              <Badge>{Math.round(score * 100)}% match</Badge>
              {canWrite && <>
                <Button size="sm" icon={<Check />} aria-label={`Accept ${node.name}`} onClick={() => void accept(node.id)}>Accept</Button>
                <Button size="sm" variant="ghost" icon={<X />} aria-label={`Dismiss ${node.name}`} onClick={() => void dismiss(node.id)}>Dismiss</Button>
              </>}
            </li>
          );
        })}
      </ul>
    </section>
  );
}
