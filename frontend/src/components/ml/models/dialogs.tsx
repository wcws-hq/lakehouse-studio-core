// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { Plus, X } from "lucide-react";
import { api } from "@/app/lib";
import { DirectoryName, DirectoryPicker } from "@/components/directory/DirectoryPicker";
import { useDirectoryNames, type DirectoryEntry } from "@/components/directory/directory";
import { Button, Dialog, Field, IconButton, Input, Select, TextArea, toast } from "@/components/shell";
import { ErrorBox } from "../ui";
import { ALIAS_RE, NAME_RULES, enc, isUcName, modelPath, validModelName, versionPath, type Model } from "./shared";

const STAGE_HINT: Record<string, string> = {
  None: "Not in any lifecycle stage",
  Staging: "Candidate under validation before production",
  Production: "Serving live traffic",
  Archived: "Retired, kept for reference",
};

/** Runs an async action for a dialog, tracking its busy state and confirming success with a toast. */
function useAction() {
  const [busy, setBusy] = useState(false);
  async function run(fn: () => Promise<void>, success: string) {
    setBusy(true);
    try { await fn(); toast.success(success); } catch (e) { toast.error(e); setBusy(false); }
  }
  return { busy, run };
}

export function CreateModelDialog({ onClose, onCreated }: { onClose: () => void; onCreated: (m: Model) => void }) {
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const { busy, run } = useAction();
  const trimmed = name.trim();
  const invalid = trimmed !== "" && !validModelName(trimmed);
  return (
    <Dialog title="Create model" onClose={onClose} width={520}
      footer={<><Button onClick={onClose} disabled={busy}>Cancel</Button>
        <Button variant="primary" loading={busy} disabled={!trimmed || invalid}
          onClick={() => run(async () => onCreated(await api<Model>("/api/models", { method: "POST", body: JSON.stringify({ name: trimmed, description: description.trim() || null }) })), "Model created")}>Create</Button></>}>
      <div className="space-y-3">
        <Field label="Name" error={invalid ? NAME_RULES : undefined}
          hint={isUcName(trimmed) ? "Created in the Unity Catalog tab." : "Use catalog.schema.model to create a Unity Catalog model, for example workspace.default.churn."}>
          <Input autoFocus invalid={invalid} value={name} maxLength={256} onChange={(e) => setName(e.target.value)} placeholder="catalog.schema.model" wrapperClassName="w-full" />
        </Field>
        <Field label="Description (optional)">
          <TextArea rows={4} value={description} onChange={(e) => setDescription(e.target.value)} />
        </Field>
      </div>
    </Dialog>
  );
}

export function RenameDialog({ name, onClose, onDone }: { name: string; onClose: () => void; onDone: (name: string) => void }) {
  const [value, setValue] = useState(name);
  const { busy, run } = useAction();
  const trimmed = value.trim();
  const invalid = trimmed !== "" && !validModelName(trimmed);
  return (
    <Dialog title="Rename model" onClose={onClose}
      footer={<><Button onClick={onClose} disabled={busy}>Cancel</Button>
        <Button variant="primary" loading={busy} disabled={!trimmed || invalid || trimmed === name}
          onClick={() => run(async () => onDone((await api<{ name: string }>(modelPath(name), { method: "PATCH", body: JSON.stringify({ name: trimmed }) })).name), "Model renamed")}>Rename</Button></>}>
      <div className="space-y-3">
        <Field label="New name" error={invalid ? NAME_RULES : undefined} hint="Changing catalog or schema moves the model to that location.">
          <Input autoFocus invalid={invalid} value={value} maxLength={256} onChange={(e) => setValue(e.target.value)} wrapperClassName="w-full" />
        </Field>
      </div>
    </Dialog>
  );
}

export function StageDialog({ name, version, current, stages, onClose, onDone }: { name: string; version: string; current: string; stages: string[]; onClose: () => void; onDone: () => void }) {
  const [stage, setStage] = useState(current);
  const [archive, setArchive] = useState(false);
  const { busy, run } = useAction();
  return (
    <Dialog title={`Transition version ${version} stage`} onClose={onClose}
      footer={<><Button onClick={onClose} disabled={busy}>Cancel</Button>
        <Button variant="primary" loading={busy} disabled={stage === current}
          onClick={() => run(async () => { await api(`${versionPath(name, version)}/stage`, { method: "POST", body: JSON.stringify({ stage, archive_existing: archive }) }); onDone(); }, `Version ${version} moved to ${stage}`)}>Transition</Button></>}>
      <div className="space-y-3">
        <Field label="Target stage"><Select value={stage} onChange={setStage} options={stages.map((s) => ({ value: s, label: s, description: STAGE_HINT[s] }))} className="w-full" /></Field>
        <label className="flex items-center gap-2">
          <input type="checkbox" className="size-4 accent-[var(--accent)]" checked={archive} onChange={(e) => setArchive(e.target.checked)} />
          Archive existing versions in the target stage
        </label>
      </div>
    </Dialog>
  );
}

export function OwnerDialog({ name, owner, onClose, onDone }: { name: string; owner: string | null; onClose: () => void; onDone: () => void }) {
  const [pick, setPick] = useState<DirectoryEntry | null>(null);
  const nameOf = useDirectoryNames();
  const { busy, run } = useAction();
  return (
    <Dialog title="Change owner" onClose={onClose}
      footer={<><Button onClick={onClose} disabled={busy}>Cancel</Button>
        <Button variant="primary" loading={busy} disabled={!pick || pick.username === owner}
          onClick={() => run(async () => { await api(`${modelPath(name)}/owner`, { method: "PUT", body: JSON.stringify({ principal_id: pick?.id }) }); onDone(); }, "Owner changed")}>Save</Button></>}>
      <div className="space-y-3">
        <Field label="Owner" hint="The owner can manage permissions, rename and delete the model.">
          <div className="flex flex-col gap-2">
            <div className="flex items-center gap-2 text-[13px]"><span className="text-[var(--muted)]">{pick ? "New owner" : "Current owner"}</span>
              <DirectoryName entry={{ kind: "user", name: pick?.name ?? (owner ? nameOf(owner) : "Nobody") }} /></div>
            <DirectoryPicker kinds={["user"]} label="Find the new owner" placeholder="Type to find a person" onPick={setPick} />
          </div>
        </Field>
      </div>
    </Dialog>
  );
}

/** Edit all tags of a model or model version; `base` is its API path. Saving applies only the differences. */
export function TagsDialog({ base, tags, onClose, onSaved }: { base: string; tags: Record<string, string>; onClose: () => void; onSaved: () => void }) {
  const [rows, setRows] = useState<{ key: string; value: string }[]>(() => Object.entries(tags).map(([key, value]) => ({ key, value })));
  const { busy, run } = useAction();
  const filled = rows.filter((r) => r.key.trim());
  const keys = filled.map((r) => r.key.trim());
  const dup = keys.length !== new Set(keys).size;
  const reserved = keys.find((k) => k.startsWith("lakehouse.") || k.startsWith("mlflow."));
  const set = (i: number, patch: Partial<{ key: string; value: string }>) => setRows((rs) => rs.map((r, j) => (j === i ? { ...r, ...patch } : r)));
  const save = () => run(async () => {
    const next = Object.fromEntries(filled.map((r) => [r.key.trim(), r.value]));
    for (const k of Object.keys(tags)) if (!(k in next)) await api(`${base}/tags/${enc(k)}`, { method: "DELETE" });
    for (const [key, value] of Object.entries(next)) if (tags[key] !== value) await api(`${base}/tags`, { method: "PUT", body: JSON.stringify({ key, value }) });
    onSaved();
  }, "Tags saved");
  return (
    <Dialog title="Edit tags" onClose={onClose} width={560}
      footer={<><Button onClick={onClose} disabled={busy}>Cancel</Button><Button variant="primary" loading={busy} disabled={dup || !!reserved} onClick={save}>Save</Button></>}>
      <div className="space-y-2">
        {dup && <ErrorBox>Tag keys must be unique.</ErrorBox>}
        {reserved && <ErrorBox>Tag keys must not start with lakehouse. or mlflow.</ErrorBox>}
        {rows.length === 0 && <div className="text-[var(--muted)]">No tags yet.</div>}
        {rows.map((r, i) => (
          <div key={i} className="flex items-center gap-2">
            <Input aria-label="Tag key" placeholder="Key" value={r.key} maxLength={250} onChange={(e) => set(i, { key: e.target.value })} wrapperClassName="flex-1" />
            <Input aria-label="Tag value" placeholder="Value" value={r.value} maxLength={5000} onChange={(e) => set(i, { value: e.target.value })} wrapperClassName="flex-1" />
            <IconButton label="Remove tag" icon={<X />} onClick={() => setRows((rs) => rs.filter((_, j) => j !== i))} />
          </div>
        ))}
        <Button icon={<Plus />} onClick={() => setRows((rs) => [...rs, { key: "", value: "" }])}>Add tag</Button>
      </div>
    </Dialog>
  );
}

/** Add and remove the aliases of one version. An alias that points at another version is moved here when saved. */
export function AliasesDialog({ name, version, modelAliases, onClose, onSaved }: { name: string; version: string; modelAliases: Record<string, string>; onClose: () => void; onSaved: () => void }) {
  const initial = Object.entries(modelAliases).filter(([, v]) => v === version).map(([a]) => a);
  const [aliases, setAliases] = useState(initial);
  const [draft, setDraft] = useState("");
  const { busy, run } = useAction();
  const trimmed = draft.trim();
  const invalid = trimmed !== "" && !ALIAS_RE.test(trimmed);
  const taken = trimmed && modelAliases[trimmed] && modelAliases[trimmed] !== version ? modelAliases[trimmed] : null;
  const add = () => { if (trimmed && !invalid && !aliases.includes(trimmed)) { setAliases([...aliases, trimmed]); setDraft(""); } };
  const save = () => run(async () => {
    for (const a of initial) if (!aliases.includes(a)) await api(`${modelPath(name)}/aliases/${enc(a)}`, { method: "DELETE" });
    for (const a of aliases) if (!initial.includes(a)) await api(`${modelPath(name)}/aliases/${enc(a)}`, { method: "PUT", body: JSON.stringify({ version }) });
    onSaved();
  }, "Aliases saved");
  return (
    <Dialog title={`Aliases of version ${version}`} onClose={onClose}
      description="An alias is a mutable name such as champion that points to one version. Use models:/name@alias to load it."
      footer={<><Button onClick={onClose} disabled={busy}>Cancel</Button><Button variant="primary" loading={busy} disabled={invalid} onClick={save}>Save</Button></>}>
      <div className="space-y-3">
        <Field label="Add alias" error={invalid ? "Use letters, digits, hyphens and underscores." : undefined}
          hint={taken ? `@${trimmed} currently points to version ${taken}. Saving moves it to version ${version}.` : undefined}>
          <div className="flex gap-2">
            <Input autoFocus value={draft} placeholder="champion" onChange={(e) => setDraft(e.target.value)} invalid={invalid} wrapperClassName="flex-1"
              onKeyDown={(e) => { if (e.key === "Enter") { e.preventDefault(); add(); } }} />
            <Button onClick={add} disabled={!trimmed || invalid}>Add</Button>
          </div>
        </Field>
        <div className="flex flex-wrap gap-1.5">
          {aliases.length === 0 && <span className="text-[var(--muted)]">This version has no aliases.</span>}
          {aliases.map((a) => (
            <span key={a} className="inline-flex items-center gap-1 rounded-md bg-[var(--accent-2-bg)] py-0.5 pl-2 pr-1 text-[12px] font-medium leading-5 text-[var(--accent-2)] shadow-[inset_0_0_0_1px_var(--accent-2-line)]">
              @{a}
              <button type="button" aria-label={`Remove alias ${a}`} onClick={() => setAliases(aliases.filter((x) => x !== a))} className="cursor-pointer rounded text-[var(--accent-2)] opacity-70 hover:opacity-100"><X size={12} /></button>
            </span>
          ))}
        </div>
      </div>
    </Dialog>
  );
}

/** Inline description editor used by the model and version pages. */
export function DescriptionEditor({ base, text, onClose, onSaved }: { base: string; text: string; onClose: () => void; onSaved: () => void }) {
  const [value, setValue] = useState(text);
  const { busy, run } = useAction();
  return (
    <div className="space-y-2">
      <TextArea autoFocus rows={8} value={value} onChange={(e) => setValue(e.target.value)} placeholder="Describe what this is and how to use it. Markdown is supported." />
      <div className="flex gap-2">
        <Button variant="primary" loading={busy} onClick={() => run(async () => { await api(base, { method: "PATCH", body: JSON.stringify({ description: value }) }); onSaved(); }, "Description saved")}>Save</Button>
        <Button onClick={onClose} disabled={busy}>Cancel</Button>
      </div>
    </div>
  );
}
