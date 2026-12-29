// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Pencil, Plus, Trash2 } from "lucide-react";
import { useState } from "react";
import { Button, Dialog, EmptyState, Field, IconButton, Input, Select, Table, toast } from "@/components/shell";
import { polSend, withEngine, type GovernedTag, type Tag, type TablePolicies } from "./api";
import { PanelCard, TagChips } from "../kit";
import { useSubmit } from "../ui";

function TagRowEditor({ tag, governed, onChange, onRemove }: { tag: Tag; governed: GovernedTag[]; onChange: (t: Tag) => void; onRemove: () => void }) {
  const g = governed.find((x) => x.key === tag.key);
  return (
    <div className="flex items-center gap-2">
      <Input aria-label="Tag key" list="governed-keys" value={tag.key} placeholder="key" onChange={(e) => onChange({ ...tag, key: e.target.value })} wrapperClassName="w-[200px]" />
      {g?.allowed_values ? (
        <Select<string> aria-label="Tag value" value={tag.value || null} placeholder="Choose a value" className="w-[240px]" onChange={(value) => onChange({ ...tag, value })}
          options={g.allowed_values.map((v) => ({ value: v, label: v }))} />
      ) : (
        <Input aria-label="Tag value" value={tag.value} placeholder="value (optional)" onChange={(e) => onChange({ ...tag, value: e.target.value })} wrapperClassName="w-[240px]" />
      )}
      <IconButton label="Remove tag" icon={<Trash2 />} size="sm" onClick={onRemove} />
    </div>
  );
}

function TagsDialog({ fqn, column, initial, governed, onClose, onDone }: { fqn: string; column: string | null; initial: Tag[]; governed: GovernedTag[]; onClose: () => void; onDone: () => void }) {
  const [tags, setTags] = useState<Tag[]>(initial.length ? initial : [{ key: "", value: "" }]);

  const { busy, submit } = useSubmit(async () => {
    await polSend("PUT", "/data/tags", withEngine({ fqn, column, tags: tags.filter((t) => t.key.trim()) }));
    toast.success(column ? `Tags on ${column} saved` : "Table tags saved");
    onDone();
  });
  return (
    <Dialog title={column ? `Tags on column ${column}` : "Table tags"} width={640} onClose={onClose}
      description="Governed tags only accept their listed values. Column masks can target every column that carries a tag." footer={<>
        <Button onClick={onClose}>Cancel</Button>
        <Button variant="primary" loading={busy} onClick={submit}>Save tags</Button>
      </>}>
      <div className="flex flex-col gap-2 pb-2">
        <datalist id="governed-keys">{governed.map((g) => <option key={g.key} value={g.key} />)}</datalist>
        {tags.map((t, i) => (
          <TagRowEditor key={i} tag={t} governed={governed} onChange={(n) => setTags(tags.map((x, j) => (j === i ? n : x)))} onRemove={() => setTags(tags.filter((_, j) => j !== i))} />
        ))}
        <div><Button icon={<Plus />} onClick={() => setTags([...tags, { key: "", value: "" }])}>Add tag</Button></div>
      </div>
    </Dialog>
  );
}

function GovernedDialog({ governed, onClose, onDone }: { governed: GovernedTag[]; onClose: () => void; onDone: () => void }) {
  const [key, setKey] = useState("");
  const [values, setValues] = useState("");
  const [description, setDescription] = useState("");
  const [busy, setBusy] = useState(false);

  async function run(fn: () => Promise<unknown>, success: string) {
    setBusy(true);
    try {
      await fn();
      toast.success(success);
      onDone();
    } catch (e) {
      toast.error(e);
    } finally {
      setBusy(false);
    }
  }
  const save = () => run(async () => {
    await polSend("PUT", `/data/tags/governed/${encodeURIComponent(key.trim())}`, { description, allowed_values: values.split(",").map((v) => v.trim()).filter(Boolean) });
    setKey(""); setValues(""); setDescription("");
  }, `Governed tag ${key.trim()} saved`);
  return (
    <Dialog title="Governed tags" width={680} onClose={onClose} description="A governed tag key only accepts the values listed here, in this table's editor and in the catalog's tag editor." footer={<Button onClick={onClose}>Close</Button>}>
      <div className="flex flex-col gap-4 pb-2">
        {governed.length === 0 ? <div className="text-[var(--muted)]">No governed tags yet.</div> : (
          <Table rows={governed} rowKey={(g) => g.key} columns={[
            { key: "key", header: "Key", width: "22%", cell: (g) => <code className="text-[12px]">{g.key}</code> },
            { key: "values", header: "Allowed values", width: "40%", cell: (g) => g.allowed_values ? g.allowed_values.join(", ") : <span className="text-[var(--muted)]">Any value</span> },
            { key: "desc", header: "Description", width: "30%", cell: (g) => g.description },
            { key: "act", header: "", width: "48px", align: "right", cell: (g) => (
              <IconButton label={`Remove governed tag ${g.key}`} icon={<Trash2 />} size="sm" disabled={busy} onClick={() => run(() => polSend("DELETE", `/data/tags/governed/${encodeURIComponent(g.key)}`), `Governed tag ${g.key} removed`)} />
            ) },
          ]} />
        )}
        <div className="flex flex-col gap-3 rounded border border-[var(--border)] p-3">
          <div className="font-semibold">Add or update a governed tag</div>
          <div className="flex gap-3">
            <Field label="Key" required className="w-[180px]"><Input value={key} onChange={(e) => setKey(e.target.value)} placeholder="sensitivity" wrapperClassName="w-full" /></Field>
            <Field label="Allowed values" className="flex-1" hint="Comma separated. Leave empty to accept any value."><Input value={values} onChange={(e) => setValues(e.target.value)} placeholder="public, internal, restricted" wrapperClassName="w-full" /></Field>
          </div>
          <Field label="Description"><Input value={description} onChange={(e) => setDescription(e.target.value)} wrapperClassName="w-full" /></Field>
          <div><Button variant="primary" loading={busy} disabled={!key.trim()} onClick={save}>Save governed tag</Button></div>
        </div>
      </div>
    </Dialog>
  );
}

export default function Tags({ fqn, data, reload }: { fqn: string; data: TablePolicies; reload: () => void }) {
  const [editing, setEditing] = useState<{ column: string | null; tags: Tag[] } | null>(null);
  const [governedOpen, setGovernedOpen] = useState(false);

  return (
    <PanelCard title="Tags" description="Classify the table and its columns. Tag based masks follow these tags."
      actions={<Button size="sm" onClick={() => setGovernedOpen(true)}>Governed tags ({data.governed_tags.length})</Button>}>
      <div className="m-3 flex flex-wrap items-center gap-3 rounded-lg border border-[var(--divider)] bg-[var(--surface-2)] px-3 py-2">
        <span className="font-semibold">Table</span>
        <span className="flex min-w-0 flex-wrap gap-1.5">{data.table_tags.length ? <TagChips tags={data.table_tags} /> : <span className="text-[var(--muted)]">No tags</span>}</span>
        <IconButton label="Edit table tags" icon={<Pencil />} size="sm" className="ml-auto" onClick={() => setEditing({ column: null, tags: data.table_tags })} />
      </div>
      {data.columns.length === 0 ? <EmptyState compact art="list" title="No columns" /> : (
        <Table rows={data.columns} rowKey={(c) => c.name} columns={[
          { key: "name", header: "Column", width: "24%", cell: (c) => <span className="font-medium" title={c.name}>{c.name}</span> },
          { key: "type", header: "Type", width: "16%", cell: (c) => <span className="text-[var(--muted)]">{c.type.toLowerCase()}</span> },
          { key: "tags", header: "Tags", className: "whitespace-normal", cell: (c) => c.tags.length ? <span className="flex flex-wrap gap-1.5"><TagChips tags={c.tags} /></span> : <span className="text-[var(--muted)]">No tags</span> },
          { key: "edit", header: "", width: "48px", align: "right", cell: (c) => <IconButton label={`Edit tags on ${c.name}`} icon={<Pencil />} size="sm" onClick={() => setEditing({ column: c.name, tags: c.tags })} /> },
        ]} />
      )}
      {editing && <TagsDialog fqn={fqn} column={editing.column} initial={editing.tags} governed={data.governed_tags} onClose={() => setEditing(null)} onDone={() => { setEditing(null); reload(); }} />}
      {governedOpen && <GovernedDialog governed={data.governed_tags} onClose={() => setGovernedOpen(false)} onDone={reload} />}
    </PanelCard>
  );
}
