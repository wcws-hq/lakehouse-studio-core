// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { api } from "@/app/lib";
import { Button, Dialog, Field, Input, Select, TextArea, toast } from "@/components/shell";
import { DEFAULT_DOMAIN_COLOR } from "./bits";
import { ChipInput, IconPicker, MarkdownEditor } from "./fields";
import type { Domain } from "./types";

export type DomainPreset = { name: string; subtitle: string; description: string; icon: string; color: string; keywords?: string[]; assetCount?: number };

const NAME_MAX = 80;

export default function DomainDialog({ domain, preset, tags, onClose, onSaved }: {
  domain?: Domain; preset?: DomainPreset; tags: string[]; onClose: () => void; onSaved: (d: Domain) => void;
}) {
  const init = domain ?? preset;
  const [source, setSource] = useState<"new" | "tag">("new");
  const [tag, setTag] = useState<string | null>(null);
  const [name, setName] = useState(init?.name ?? "");
  const [subtitle, setSubtitle] = useState(init?.subtitle ?? "");
  const [description, setDescription] = useState(init?.description ?? "");
  const [icon, setIcon] = useState(init?.icon ?? "briefcase");
  const [color, setColor] = useState(init?.color ?? DEFAULT_DOMAIN_COLOR);
  const [tech, setTech] = useState(domain?.technical_contacts ?? []);
  const [biz, setBiz] = useState(domain?.business_contacts ?? []);
  const [addMatches, setAddMatches] = useState(true);
  const [busy, setBusy] = useState(false);
  const nameError = name.includes('"') ? "Names cannot contain double quotes." : null;
  const canSave = name.trim() !== "" && !nameError && (source === "new" || tag !== null || !!domain);

  async function save() {
    if (busy) return;
    setBusy(true);
    try {
      const body = { name: name.trim(), subtitle, description, icon, color, technical_contacts: tech, business_contacts: biz };
      const saved = domain
        ? await api<Domain>(`/api/discover/domains/${domain.id}`, { method: "PATCH", body: JSON.stringify(body) })
        : await api<Domain>("/api/discover/domains", { method: "POST", body: JSON.stringify({ ...body, tag: source === "tag" ? tag : null, assign_keywords: preset?.keywords && addMatches ? preset.keywords : [] }) });
      toast.success(domain ? `Saved domain ${saved.name}` : `Created domain ${saved.name}`);
      onSaved(saved);
    } catch (e) {
      toast.error(e);
      setBusy(false);
    }
  }

  return (
    <Dialog title={domain ? "Edit domain" : "Create domain"} onClose={onClose} width={860}
      description={domain ? "Change how this business area looks and who to ask about it." : "Group related assets under one business area."}
      footer={<><Button onClick={onClose}>Cancel</Button><Button variant="primary" loading={busy} disabled={!canSave} onClick={() => void save()}>{domain ? "Save" : "Create"}</Button></>}>
      <form className="flex flex-col gap-4" onSubmit={(e) => { e.preventDefault(); if (canSave) void save(); }}>
        <div className="flex flex-wrap items-end gap-3">
          <div className="flex flex-col gap-1"><span className="font-medium">Icon</span><IconPicker icon={icon} color={color} onChange={(i, c) => { setIcon(i); setColor(c); }} /></div>
          {!domain && (
            <div className="flex w-[160px] flex-col gap-1"><span className="font-medium">Source</span>
              <Select<"new" | "tag"> value={source} onChange={setSource} aria-label="Source" options={[{ value: "new", label: "New domain" }, { value: "tag", label: "Existing tag" }]} /></div>
          )}
          {source === "tag" && !domain && (
            <div className="flex w-[240px] flex-col gap-1"><span className="font-medium">Tag</span>
              <Select value={tag} onChange={(t) => { setTag(t); if (!name.trim()) setName(t.replace(/^.*: /, "")); }} aria-label="Tag" placeholder={tags.length ? "Select a tag" : "No tags exist yet"} options={tags.map((t) => ({ value: t, label: t }))} /></div>
          )}
          <div className="flex min-w-[220px] flex-1 flex-col gap-1"><span className="font-medium">Name</span>
            <Input autoFocus value={name} onChange={(e) => setName(e.target.value)} placeholder="Domain name" aria-label="Name" wrapperClassName="w-full" maxLength={NAME_MAX} invalid={!!nameError} /></div>
        </div>
        {nameError && <p role="alert" className="-mt-2 text-[12px] text-[var(--err)]">{nameError}</p>}
        <Field label="Subtitle"><TextArea rows={2} value={subtitle} onChange={(e) => setSubtitle(e.target.value)} placeholder="One line shown on the domain card" maxLength={160} /></Field>
        <div className="flex flex-col gap-1"><span className="font-medium">Description</span>
          <MarkdownEditor value={description} onChange={setDescription} placeholder="What business area does this domain cover?" /></div>
        <div className="grid gap-4 md:grid-cols-2">
          <div className="flex flex-col gap-1"><span className="font-medium">Technical contacts</span><ChipInput label="Technical contacts" value={tech} onChange={setTech} placeholder="Type a name and press Enter to add" /></div>
          <div className="flex flex-col gap-1"><span className="font-medium">Business contacts</span><ChipInput label="Business contacts" value={biz} onChange={setBiz} placeholder="Type a name and press Enter to add" /></div>
        </div>
        {!domain && preset?.keywords && (
          <label className="flex items-center gap-2"><input type="checkbox" className="size-4 accent-[var(--accent)]" checked={addMatches} onChange={(e) => setAddMatches(e.target.checked)} />
            Add the {preset.assetCount ?? 0} matching {preset.assetCount === 1 ? "asset" : "assets"} to this domain</label>
        )}
        {!domain && source === "tag" && tag && <p className="text-[var(--muted)]">Every asset tagged {tag} is added to this domain when it is created.</p>}
      </form>
    </Dialog>
  );
}

/** Confirmation before a domain is deleted. Calls the API and reports through a toast. */
export function DeleteDomainDialog({ domain, onClose, onDeleted }: { domain: Domain; onClose: () => void; onDeleted: (d: Domain) => void }) {
  const [busy, setBusy] = useState(false);
  async function remove() {
    if (busy) return;
    setBusy(true);
    try {
      await api(`/api/discover/domains/${domain.id}`, { method: "DELETE" });
      toast.success(`Deleted domain ${domain.name}`);
      onDeleted(domain);
    } catch (e) {
      toast.error(e);
      onClose();
    }
  }
  return (
    <Dialog title={`Delete ${domain.name}?`} onClose={onClose} width={440}
      footer={<><Button onClick={onClose}>Cancel</Button><Button variant="danger" loading={busy} onClick={() => void remove()}>Delete domain</Button></>}>
      <p>The domain is removed and its {domain.asset_count} {domain.asset_count === 1 ? "asset keeps" : "assets keep"} all other metadata. This cannot be undone.</p>
    </Dialog>
  );
}
