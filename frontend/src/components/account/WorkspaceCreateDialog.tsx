// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { api } from "@/app/lib";
import { Check } from "@/components/admin/ui";
import { Button, Dialog, Field, Input, Select, Spinner, TextArea, toast } from "@/components/shell";
import { ColorPicker } from "@/components/env/ColorPicker";
import { slugify, slugProblem } from "@/components/env/envColor";
import { useEnvironment } from "@/components/env/envStore";
import type { EnvColor } from "@/components/env/types";
import type { Workspace } from "./WorkspaceApi";

type Template = "empty" | "clone";

/** Create a workspace, empty or as a snapshot of an existing one. `cloneFrom` opens the dialog on the clone template with that source. */
export function WorkspaceCreateDialog({ workspaces, cloneFrom, onClose, onCreated }: {
  workspaces: Workspace[]; cloneFrom?: Workspace; onClose: () => void; onCreated: (w: Workspace) => void;
}) {
  const { refresh } = useEnvironment();
  const [name, setName] = useState(cloneFrom ? `${cloneFrom.name} copy` : "");
  const [slug, setSlug] = useState(cloneFrom ? slugify(`${cloneFrom.name} copy`) : "");
  const [slugEdited, setSlugEdited] = useState(false);
  const [description, setDescription] = useState("");
  const [region, setRegion] = useState(cloneFrom?.region ?? "local");
  const [label, setLabel] = useState("");
  const [template, setTemplate] = useState<Template>(cloneFrom ? "clone" : "empty");
  const [source, setSource] = useState(cloneFrom?.slug ?? workspaces.find((w) => w.is_default)?.slug ?? workspaces[0]?.slug ?? "");
  const [excludeSecrets, setExcludeSecrets] = useState(true);
  const [color, setColor] = useState<EnvColor>("blue");
  const [isProtected, setIsProtected] = useState(false);
  const [schedulers, setSchedulers] = useState(true);
  const [busy, setBusy] = useState(false);

  const problem = slug ? slugProblem(slug, workspaces.map((w) => w.slug)) : null;
  const valid = name.trim() !== "" && slug !== "" && !problem && region.trim() !== "" && (template === "empty" || source !== "");

  function onName(v: string) {
    setName(v);
    if (!slugEdited) setSlug(slugify(v));
  }

  async function create() {
    setBusy(true);
    try {
      const body = {
        name: name.trim(), slug, description: description.trim(), region: region.trim(), label: label.trim(), color, protected: isProtected,
        run_schedulers: schedulers, template, ...(template === "clone" ? { clone_from: source, exclude_secrets: excludeSecrets } : {}),
      };
      const created = await api<Workspace>("/api/account/workspaces", { method: "POST", body: JSON.stringify(body) });
      toast.success(`Workspace ${created.name} created`);
      void refresh();
      onCreated(created);
      onClose();
    } catch (e) {
      toast.error(e);
      setBusy(false);
    }
  }

  return (
    <Dialog title="Create workspace" onClose={onClose} width={560} dismissOnBackdrop={!busy}
      footer={<><Button onClick={onClose} disabled={busy}>Cancel</Button><Button variant="primary" disabled={!valid} loading={busy} onClick={() => void create()}>Create workspace</Button></>}>
      <form className="flex flex-col gap-4 text-[13px]" onSubmit={(e) => { e.preventDefault(); if (valid && !busy) void create(); }}>
        {busy && (
          <div role="status" className="flex items-center gap-2 rounded-lg border border-[var(--accent-line)] bg-[var(--accent-bg)] px-3 py-2 text-[var(--accent-text)]">
            <Spinner size={16} />{template === "clone" ? "Creating the workspace and copying data from the source. This can take a while." : "Creating the workspace."}
          </div>
        )}
        <Field label="Name" required><Input value={name} onChange={(e) => onName(e.target.value)} placeholder="Marketing analytics" disabled={busy} /></Field>
        <Field label="Slug" required error={problem} hint="Used in URLs and file paths. It cannot be changed later.">
          <Input value={slug} onChange={(e) => { setSlug(e.target.value); setSlugEdited(true); }} invalid={!!problem} placeholder="marketing" className="mono" disabled={busy} />
        </Field>
        <Field label="Description"><TextArea value={description} onChange={(e) => setDescription(e.target.value)} rows={2} disabled={busy} /></Field>
        <div className="grid grid-cols-2 gap-4">
          <Field label="Region" required hint="Where the workspace runs. All workspaces of this install run on this machine, so this is a tag.">
            <Input value={region} onChange={(e) => setRegion(e.target.value)} maxLength={80} placeholder="local" disabled={busy} />
          </Field>
          <Field label="Label" hint="A free tag for grouping, such as a team or a cost center.">
            <Input value={label} onChange={(e) => setLabel(e.target.value)} maxLength={80} placeholder="finance" disabled={busy} />
          </Field>
        </div>
        <div className="flex flex-col gap-1">
          <span className="font-medium">Start from</span>
          <Select<Template> aria-label="Template" value={template} onChange={setTemplate} disabled={busy}
            options={[{ value: "empty", label: "Empty workspace", description: "No data, queries or settings" }, { value: "clone", label: "Clone a workspace", description: "Copy the data of an existing workspace" }]} />
        </div>
        {template === "clone" && (
          <div className="flex flex-col gap-3 rounded-lg border border-[var(--line)] bg-[var(--surface-1)] p-3">
            <div className="flex flex-col gap-1">
              <span className="font-medium">Source workspace</span>
              <Select aria-label="Source workspace" value={source} onChange={setSource} disabled={busy} options={workspaces.map((w) => ({ value: w.slug, label: w.name }))} />
            </div>
            <Check checked={excludeSecrets} onChange={setExcludeSecrets} disabled={busy}>Exclude secrets (keys, tokens and passwords are not copied)</Check>
          </div>
        )}
        <div className="flex flex-col gap-1">
          <span className="font-medium">Color</span>
          <ColorPicker value={color} onChange={setColor} />
        </div>
        <div className="flex flex-col gap-2">
          <Check checked={isProtected} onChange={setIsProtected} disabled={busy}>Protected workspace (shown with a prominent banner)</Check>
          <Check checked={schedulers} onChange={setSchedulers} disabled={busy}>Run schedulers continuously (otherwise the workspace starts on first use and stops when idle)</Check>
        </div>
        <button type="submit" hidden />
      </form>
    </Dialog>
  );
}
