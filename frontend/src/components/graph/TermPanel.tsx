// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { CheckCircle2, Link2, Network, Pencil, Trash2, Unlink } from "lucide-react";
import Link from "next/link";
import { useEffect, useState } from "react";
import { api } from "@/app/lib";
import { Badge, Button, Chip, Dialog, EmptyState, IconButton, IconTile, Skeleton, toast } from "@/components/shell";
import { timeAgo } from "@/components/workspace/ui";
import LinkAssetsDialog from "./LinkAssetsDialog";
import TermDialog from "./TermDialog";
import TermSuggestions from "./TermSuggestions";
import { styleOf } from "./kinds";
import type { Term, TermDetail } from "./types";

/** Detail of one glossary term: definition, hierarchy, linked assets and suggestions. `rev` re-reads after a change anywhere. */
export default function TermPanel({ id, rev, canWrite, onSelect, onChanged }: { id: string; rev: number; canWrite: boolean; onSelect: (id: string | null) => void; onChanged: () => void }) {
  const [term, setTerm] = useState<TermDetail | null>(null);
  const [missing, setMissing] = useState(false);
  const [editing, setEditing] = useState(false);
  const [linking, setLinking] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    let live = true;
    api<TermDetail>(`/api/graph/glossary/${id}`, { quiet: true }).then((t) => { if (live) { setTerm(t); setMissing(false); } }).catch(() => { if (live) setMissing(true); });
    return () => { live = false; };
  }, [id, rev]);

  if (missing) return <EmptyState title="Term not found" description="It may have been deleted." action={<Button onClick={() => onSelect(null)}>Close</Button>} />;
  if (!term || term.id !== id) return <div className="space-y-3 p-5"><Skeleton className="h-6 w-1/2" /><Skeleton className="h-16 w-full" /><Skeleton className="h-24 w-full" /></div>;

  async function toggleStatus(t: TermDetail) {
    setBusy(true);
    try {
      await api<Term>(`/api/graph/glossary/${t.id}`, { method: "PATCH", body: JSON.stringify({ status: t.status === "approved" ? "draft" : "approved" }) });
      toast.success(t.status === "approved" ? "Term moved back to draft" : "Term approved");
      onChanged();
    } catch { /* shown by api() */ }
    setBusy(false);
  }

  async function remove(t: TermDetail) {
    setBusy(true);
    try {
      await api(`/api/graph/glossary/${t.id}`, { method: "DELETE" });
      toast.success("Term deleted");
      setDeleting(false);
      onSelect(null);
      onChanged();
    } catch { /* shown by api() */ }
    setBusy(false);
  }

  async function unlink(assetId: string) {
    try {
      await api(`/api/graph/glossary/${id}/links?asset_id=${encodeURIComponent(assetId)}`, { method: "DELETE" });
      onChanged();
    } catch { /* shown by api() */ }
  }

  const linked = new Set(term.assets.map((a) => a.node.id));
  return (
    <div className="space-y-5 p-5">
      <header className="flex flex-wrap items-start gap-3">
        <div className="min-w-0 flex-[1_1_16rem]">
          <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
            <h2 className="min-w-0 break-words text-[18px] font-semibold tracking-tight">{term.name}</h2>
            <Badge tone={term.status === "approved" ? "ok" : "neutral"}>{term.status === "approved" ? "Approved" : "Draft"}</Badge>
          </div>
          <p className="mt-1 text-[12px] text-[var(--muted)]">
            Owner {term.owner || "none"} · Updated {timeAgo(term.updated_at)}{term.approved_by ? ` · Approved by ${term.approved_by}` : ""}
          </p>
        </div>
        {canWrite && (
          <div className="flex gap-2">
            <Button icon={<CheckCircle2 />} loading={busy} onClick={() => void toggleStatus(term)}>{term.status === "approved" ? "Unapprove" : "Approve"}</Button>
            <Button icon={<Pencil />} onClick={() => setEditing(true)}>Edit</Button>
            <IconButton label="Delete term" icon={<Trash2 />} onClick={() => setDeleting(true)} />
          </div>
        )}
      </header>

      <p className="whitespace-pre-wrap text-[13px] leading-5">{term.definition || <span className="text-[var(--muted)]">No definition yet.</span>}</p>

      {term.synonyms.length > 0 && (
        <div className="flex flex-wrap items-center gap-1.5">
          <span className="text-[12px] text-[var(--muted)]">Synonyms</span>
          {term.synonyms.map((s) => <Badge key={s}>{s}</Badge>)}
        </div>
      )}

      {(term.parent_id || term.children.length > 0) && (
        <div className="space-y-2">
          {term.parent_id && (
            <div className="flex flex-wrap items-center gap-1.5">
              <span className="text-[12px] text-[var(--muted)]">Parent</span>
              <Chip onClick={() => onSelect(term.parent_id)}>{term.parent_name ?? "Parent term"}</Chip>
            </div>
          )}
          {term.children.length > 0 && (
            <div className="flex flex-wrap items-center gap-1.5">
              <span className="text-[12px] text-[var(--muted)]">Children</span>
              {term.children.map((c) => <Chip key={c.id} onClick={() => onSelect(c.id)}>{c.name}</Chip>)}
            </div>
          )}
        </div>
      )}

      <section aria-label="Linked assets">
        <div className="mb-2 flex items-center gap-2">
          <h3 className="flex-1 text-[13px] font-semibold">Linked assets ({term.assets.length})</h3>
          {canWrite && <Button size="sm" icon={<Link2 />} onClick={() => setLinking(true)}>Link assets</Button>}
        </div>
        {term.assets.length === 0 ? (
          <p className="rounded-lg border border-dashed border-[var(--divider)] px-3 py-4 text-center text-[12px] text-[var(--muted)]">No assets use this term yet.</p>
        ) : (
          <ul className="divide-y divide-[var(--divider)] rounded-lg border border-[var(--divider)]">
            {term.assets.map(({ node }) => {
              const { icon: Icon, hue } = styleOf(node.kind);
              return (
                <li key={node.id} className="flex items-center gap-3 px-3 py-2">
                  <IconTile icon={<Icon />} hue={hue} size="sm" />
                  <div className="min-w-0 flex-1">
                    {node.href ? <Link href={node.href} className="block truncate text-[13px] hover:underline">{node.name}</Link> : <span className="block truncate text-[13px]">{node.name}</span>}
                    <span className="block truncate text-[12px] text-[var(--muted)]">{node.kind_label}{node.fqn ? ` · ${node.fqn}` : ""}</span>
                  </div>
                  <Link href={`/graph?node=${encodeURIComponent(node.id)}`} aria-label={`Open ${node.name} in graph`} className="inline-flex items-center gap-1 text-[12px] text-[var(--link)] hover:underline">
                    <Network className="size-3.5" />Open in graph
                  </Link>
                  {canWrite && <IconButton size="sm" label={`Unlink ${node.name}`} icon={<Unlink />} onClick={() => void unlink(node.id)} />}
                </li>
              );
            })}
          </ul>
        )}
      </section>

      <TermSuggestions termId={id} rev={rev} canWrite={canWrite} onChanged={onChanged} />

      {editing && <TermDialog term={term} onClose={() => setEditing(false)} onSaved={() => { setEditing(false); onChanged(); }} />}
      {linking && <LinkAssetsDialog termId={id} linked={linked} onClose={() => setLinking(false)} onLinked={() => { setLinking(false); onChanged(); }} />}
      {deleting && (
        <Dialog title="Delete term" onClose={() => setDeleting(false)}
          footer={<><Button onClick={() => setDeleting(false)}>Cancel</Button><Button variant="danger" loading={busy} onClick={() => void remove(term)}>Delete</Button></>}>
          <p>Delete <b>{term.name}</b>? Its links to assets are removed. Child terms become top-level terms.</p>
        </Dialog>
      )}
    </div>
  );
}
