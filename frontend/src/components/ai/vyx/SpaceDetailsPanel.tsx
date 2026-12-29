// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { useState, type ReactNode } from "react";
import { BadgeCheck, Database, MoreVertical, Plus, Star, TriangleAlert, User, Users, X } from "lucide-react";
import { api } from "@/app/lib";
import { Badge, Button, IconButton, IconTile, Menu, toast } from "@/components/shell";
import { ConfirmDialog, useFetch } from "@/components/admin/ui";
import { canEditSpace } from "./spaceApi";
import { ObjectAccessDialog } from "@/components/rbac/ObjectAccessDialog";
import { levelLabel } from "@/components/rbac/accessLevels";
import type { VyxSpace } from "./types";
import { spaceHue } from "./ui";
import { VyxIcon } from "./VyxIcon";

type Perms = { entries: { principal_kind: string; principal_id: string; level: string; name: string }[] };

export function fmtDateTime(iso: string): string {
  const d = new Date(iso);
  return `${d.toLocaleDateString("en-US", { month: "short", day: "numeric", year: "numeric" })}, ${d.toLocaleTimeString("en-US", { hour: "2-digit", minute: "2-digit" })}`;
}

function Section({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="mt-4 border-t border-[var(--divider)] pt-4">
      <h4 className="mb-2 text-[12px] font-semibold uppercase tracking-wide text-[var(--muted)]">{title}</h4>
      {children}
    </section>
  );
}

/** Side panel on the list page: facts, who has access, and tags of one space. */
export default function SpaceDetailsPanel({ space, onClose, onFavorite, onChanged, onDeleted, onCloned }:
  { space: VyxSpace; onClose: () => void; onFavorite: (s: VyxSpace) => void; onChanged: (s: VyxSpace) => void; onDeleted: () => void; onCloned: (s: VyxSpace) => void }) {
  const perms = useFetch<Perms>(`/api/ml-permissions/vyx-space/${encodeURIComponent(space.id)}`);
  const [sharing, setSharing] = useState(false);
  const [addingTag, setAddingTag] = useState(false);
  const [tag, setTag] = useState("");
  const [removing, setRemoving] = useState(false);

  async function saveTags(tags: string[]) {
    try { onChanged(await api<VyxSpace>(`/api/vyx/spaces/${space.id}`, { method: "PATCH", body: JSON.stringify({ tags }) })); toast.success("Tags updated"); } catch (e) { toast.error(e); }
  }

  const row = "flex items-center gap-2.5 py-1";
  const editable = canEditSpace(space);
  return (
    <aside aria-label="Vyx space details" className="sticky top-4 h-fit w-[320px] shrink-0 overflow-hidden rounded-xl border border-[var(--line)] bg-[var(--surface-1)] p-4 shadow-[var(--shadow-card)]">
      <div className="flex items-center">
        <h2 className="flex-1 text-[12px] font-semibold uppercase tracking-wide text-[var(--muted)]">Space details</h2>
        <Menu align="end" trigger={<IconButton size="sm" label="Actions" icon={<MoreVertical />} />}
          items={[
            { label: "Open", href: `/vyx/${space.id}` },
            { label: "Clone", onSelect: async () => { try { onCloned(await api<VyxSpace>(`/api/vyx/spaces/${space.id}/clone`, { method: "POST" })); toast.success("Space cloned"); } catch (e) { toast.error(e); } } },
            { type: "separator" },
            { label: "Delete", danger: true, disabled: space.access !== "CAN_MANAGE", onSelect: () => setRemoving(true) },
          ]} />
        <IconButton size="sm" label="Close" icon={<X />} onClick={onClose} />
      </div>
      <div className="mt-3 flex items-start gap-3">
        <IconTile icon={<VyxIcon />} hue={spaceHue(space.id)} size="lg" glow />
        <div className="min-w-0 flex-1">
          <h3 className="text-[16px] font-semibold leading-6">
            <Link href={`/vyx/${space.id}`} className="break-words hover:text-[var(--accent-text)] hover:underline">{space.name}</Link>{" "}
            <button type="button" aria-label={space.favorite ? "Remove from favorites" : "Add to favorites"} onClick={() => onFavorite(space)} className="inline-flex cursor-pointer align-middle"><Star size={16} className={space.favorite ? "fill-[var(--warn)] text-[var(--warn)]" : "text-[var(--muted)] hover:text-[var(--text)]"} /></button>
          </h3>
          <div className="mt-1 flex flex-wrap items-center gap-1.5">
            <Badge tone="cyan" icon={<Database />}>{space.engine}, {space.tables.length} table{space.tables.length === 1 ? "" : "s"}</Badge>
            {space.certification === "certified" && <Badge tone="info" icon={<BadgeCheck />}>Certified</Badge>}
            {space.certification === "deprecated" && <Badge tone="warn" icon={<TriangleAlert />}>Deprecated</Badge>}
          </div>
        </div>
      </div>
      {space.description && <p className="mt-3 break-words text-[var(--muted)]">{space.description}</p>}

      <Section title="About">
        <dl className="grid grid-cols-[92px_1fr] gap-y-1.5">
          <dt className="text-[var(--muted)]">Owner</dt><dd className="min-w-0 break-words">{space.owner}</dd>
          <dt className="text-[var(--muted)]">Created</dt><dd>{fmtDateTime(space.created_at)}</dd>
          <dt className="text-[var(--muted)]">Modified</dt><dd>{fmtDateTime(space.updated_at)}</dd>
        </dl>
      </Section>

      <Section title="Permissions">
        <div className={row}><User size={16} className="shrink-0 text-[var(--muted)]" /><span className="min-w-0 flex-1 truncate">{space.owner}</span><Badge tone="violet">Can Manage</Badge></div>
        <div className={row}><Users size={16} className="shrink-0 text-[var(--muted)]" /><span className="flex-1">Admins</span><Badge tone="violet">Can Manage</Badge></div>
        {perms.data?.entries.map((e) => (
          <div key={`${e.principal_kind}:${e.principal_id}`} className={row}>
            {e.principal_kind === "group" ? <Users size={16} className="shrink-0 text-[var(--muted)]" /> : <User size={16} className="shrink-0 text-[var(--muted)]" />}
            <span className="min-w-0 flex-1 truncate">{e.name}</span><Badge>{levelLabel(e.level)}</Badge>
          </div>
        ))}
        <Button size="sm" className="mt-3" onClick={() => setSharing(true)}>Share</Button>
      </Section>

      <Section title="Tags">
        <div className="flex flex-wrap items-center gap-1.5">
          {space.tags.map((t) => (
            <Badge key={t} className="gap-1 pr-1">
              <span className="max-w-[160px] truncate">{t}</span>{editable && <button type="button" aria-label={`Remove tag ${t}`} onClick={() => { void saveTags(space.tags.filter((x) => x !== t)); }} className="cursor-pointer rounded-full text-[var(--muted)] hover:text-[var(--text)]"><X size={12} /></button>}
            </Badge>
          ))}
          {addingTag ? (
            <input autoFocus value={tag} onChange={(e) => setTag(e.target.value)} placeholder="Tag name" aria-label="New tag" maxLength={40}
              onBlur={() => { setAddingTag(false); setTag(""); }}
              onKeyDown={(e) => {
                if (e.key === "Escape") { setAddingTag(false); setTag(""); }
                if (e.key === "Enter" && tag.trim()) { void saveTags([...space.tags, tag.trim()]); setAddingTag(false); setTag(""); }
              }}
              className="h-6 w-[120px] rounded border border-[var(--accent)] bg-[var(--surface-2)] px-2 text-[12px] outline-none shadow-[0_0_0_3px_var(--ring)]" />
          ) : editable && <Button size="sm" icon={<Plus />} onClick={() => setAddingTag(true)}>Add tag</Button>}
          {space.tags.length === 0 && !editable && <span className="text-[var(--muted)]">None</span>}
        </div>
      </Section>

      {sharing && <ObjectAccessDialog open kind="vyx-space" objectId={space.id} title={space.name} canEdit={space.access === "CAN_MANAGE"} link={`${window.location.origin}/vyx/${space.id}`} onChanged={perms.reload} onClose={() => setSharing(false)} />}
      {removing && <ConfirmDialog danger title="Delete Vyx space" confirmLabel="Delete" onClose={() => setRemoving(false)}
        body={<>Delete <strong>{space.name}</strong> with its conversations, feedback and benchmarks? This cannot be undone.</>}
        onConfirm={async () => { await api(`/api/vyx/spaces/${space.id}`, { method: "DELETE" }); toast.success("Space deleted"); onDeleted(); }} />}
    </aside>
  );
}
