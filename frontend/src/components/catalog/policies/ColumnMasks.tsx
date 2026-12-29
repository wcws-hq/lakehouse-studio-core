// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { MoreVertical, Plus } from "lucide-react";
import { useState } from "react";
import { Badge, Button, Dialog, EmptyState, Field, IconButton, Input, Menu, Select, Table, TextArea, toast } from "@/components/shell";
import ConditionEditor, { EMPTY_CONDITION } from "./ConditionEditor";
import { describeCondition, describeMask, polSend, withEngine, type ColumnMask, type Condition, type MaskSpec, type TablePolicies } from "./api";
import { ConfirmDialog } from "../DropDialog";
import { PanelCard } from "../kit";
import { useSubmit } from "../ui";

function MaskDialog({ fqn, data, existing, onClose, onDone }: { fqn: string; data: TablePolicies; existing: ColumnMask | null; onClose: () => void; onDone: () => void }) {
  const [name, setName] = useState(existing?.name ?? "");
  const [target, setTarget] = useState<"column" | "tag">(existing?.target ?? "column");
  const [column, setColumn] = useState(existing?.column ?? data.columns[0]?.name ?? "");
  const [tagKey, setTagKey] = useState(existing?.tag_key ?? data.governed_tags[0]?.key ?? "");
  const [tagValue, setTagValue] = useState(existing?.tag_value ?? "");
  const [mask, setMask] = useState<MaskSpec>(existing?.mask ?? { kind: "email" });
  const [description, setDescription] = useState(existing?.description ?? "");
  const [condition, setCondition] = useState<Condition>(existing?.condition ?? { ...EMPTY_CONDITION, mode: "exempt" });

  const valid = name.trim() && (target === "column" ? column : tagKey.trim()) && (mask.kind !== "custom" || (mask.sql ?? "").includes("{col}"));

  const { busy, submit } = useSubmit(async () => {
    const body = withEngine({
      name, target, fqn: target === "column" ? fqn : "", column: target === "column" ? column : "", tag_key: target === "tag" ? tagKey : "", tag_value: target === "tag" ? tagValue : "",
      mask, description, condition, enabled: existing?.enabled ?? true,
    });
    if (existing) await polSend("PUT", `/data/column-masks/${existing.id}`, body);
    else await polSend("POST", "/data/column-masks", body);
    toast.success(existing ? "Column mask saved" : "Column mask added");
    onDone();
  });

  return (
    <Dialog title={existing ? "Edit column mask" : "Add column mask"} width={640} onClose={onClose}
      description="The masked value replaces the real one in every query by the people the mask applies to, including filters and joins on that column." footer={<>
        <Button onClick={onClose}>Cancel</Button>
        <Button variant="primary" loading={busy} disabled={!valid} onClick={submit}>{existing ? "Save" : "Add mask"}</Button>
      </>}>
      <div className="flex flex-col gap-4 pb-2">
        <Field label="Name" required><Input autoFocus value={name} onChange={(e) => setName(e.target.value)} wrapperClassName="w-full" placeholder="Hide emails from viewers" /></Field>
        <div className="flex gap-4">
          <Field label="Mask" className="w-[200px]">
            <Select<"column" | "tag"> aria-label="Mask target" value={target} onChange={setTarget} options={[{ value: "column", label: "One column" }, { value: "tag", label: "Every column with a tag" }]} />
          </Field>
          {target === "column" ? (
            <Field label="Column" required className="flex-1">
              <Select<string> aria-label="Column" value={column} onChange={setColumn} options={data.columns.map((c) => ({ value: c.name, label: c.name, description: c.type.toLowerCase() }))} />
            </Field>
          ) : (
            <>
              <Field label="Tag key" required className="flex-1" hint="Applies in every table where a column carries this tag.">
                <Input value={tagKey} onChange={(e) => setTagKey(e.target.value)} wrapperClassName="w-full" list="governed-tag-keys" placeholder="pii" />
                <datalist id="governed-tag-keys">{data.governed_tags.map((g) => <option key={g.key} value={g.key} />)}</datalist>
              </Field>
              <Field label="Tag value" className="w-[160px]" hint="Empty matches any value."><Input value={tagValue} onChange={(e) => setTagValue(e.target.value)} wrapperClassName="w-full" /></Field>
            </>
          )}
        </div>
        <Field label="Mask function">
          <Select<string> aria-label="Mask function" value={mask.kind} onChange={(kind) => setMask({ kind })} options={data.mask_kinds.map((k) => ({ value: k.id, label: k.label }))} />
        </Field>
        {mask.kind === "partial" && (
          <div className="flex gap-4">
            <Field label="Keep first characters"><Input type="number" min={0} max={32} value={mask.keep_first ?? 1} onChange={(e) => setMask({ ...mask, keep_first: Number(e.target.value) })} wrapperClassName="w-[140px]" /></Field>
            <Field label="Keep last characters"><Input type="number" min={0} max={32} value={mask.keep_last ?? 0} onChange={(e) => setMask({ ...mask, keep_last: Number(e.target.value) })} wrapperClassName="w-[140px]" /></Field>
          </div>
        )}
        {mask.kind === "redact" && <Field label="Replacement text"><Input value={mask.text ?? "****"} onChange={(e) => setMask({ ...mask, text: e.target.value })} wrapperClassName="w-[240px]" /></Field>}
        {mask.kind === "custom" && (
          <Field label="SQL expression" required hint="Use {col} for the column, for example CASE WHEN {col} IS NULL THEN NULL ELSE 'redacted' END.">
            <TextArea className="font-mono" rows={3} value={mask.sql ?? ""} onChange={(e) => setMask({ ...mask, sql: e.target.value })} />
          </Field>
        )}
        <Field label="Description"><Input value={description} onChange={(e) => setDescription(e.target.value)} wrapperClassName="w-full" /></Field>
        <ConditionEditor value={condition} onChange={setCondition} principals={data.principals} />
      </div>
    </Dialog>
  );
}

export default function ColumnMasks({ fqn, data, reload }: { fqn: string; data: TablePolicies; reload: () => void }) {
  const [dialog, setDialog] = useState<{ existing: ColumnMask | null } | null>(null);
  const [removing, setRemoving] = useState<ColumnMask | null>(null);
  const rows: (ColumnMask & { matching_columns?: string[] })[] = [...data.column_masks, ...data.tag_masks];

  async function toggle(m: ColumnMask) {
    try {
      await polSend("PUT", `/data/column-masks/${m.id}`, withEngine({
        name: m.name, target: m.target, fqn: m.fqn, column: m.column, tag_key: m.tag_key, tag_value: m.tag_value, mask: m.mask,
        description: m.description, condition: m.condition, enabled: !m.enabled,
      }));
      toast.success(m.enabled ? "Column mask disabled" : "Column mask enabled");
      reload();
    } catch (e) {
      toast.error(e);
    }
  }

  return (
    <PanelCard title="Column masks" description="Replace sensitive values for the people a mask applies to."
      actions={<Button size="sm" icon={<Plus />} onClick={() => setDialog({ existing: null })}>Add column mask</Button>}>
      {rows.length === 0 ? (
        <EmptyState compact art="list" title="No column masks on this table" description="Everyone with SELECT sees real values in every column." />
      ) : (
        <Table rows={rows} rowKey={(m) => m.id} columns={[
          { key: "name", header: "Name", width: "18%", cell: (m) => <span className="font-medium">{m.name}</span> },
          { key: "target", header: "Target", width: "20%", cell: (m) => m.target === "column"
            ? <code className="text-[12px]">{m.column}</code>
            : <span title={(m.matching_columns ?? []).join(", ")}>Tag <code className="text-[12px]">{m.tag_key}{m.tag_value ? `=${m.tag_value}` : ""}</code>{" "}
              <span className="text-[var(--muted)]">({(m.matching_columns ?? []).length} here)</span></span> },
          { key: "mask", header: "Mask", cell: (m) => <span title={describeMask(m.mask)}>{describeMask(m.mask)}</span> },
          { key: "who", header: "Applies to", width: "22%", cell: (m) => <span title={describeCondition(m.condition)}>{describeCondition(m.condition)}</span> },
          { key: "state", header: "Status", width: "104px", cell: (m) => (
            <button type="button" aria-label={`${m.enabled ? "Disable" : "Enable"} ${m.name}`} onClick={() => toggle(m)}>
              <Badge tone={m.enabled ? "ok" : "neutral"} dot>{m.enabled ? "Enabled" : "Disabled"}</Badge>
            </button>
          ) },
          { key: "actions", header: "", width: "48px", align: "right", cell: (m) => (
            <Menu align="end" trigger={<IconButton label={`Actions for ${m.name}`} icon={<MoreVertical />} size="sm" />} items={[
              { label: "Edit", onSelect: () => setDialog({ existing: m }) },
              { label: "Delete", danger: true, onSelect: () => setRemoving(m) },
            ]} />
          ) },
        ]} />
      )}
      {dialog && <MaskDialog fqn={fqn} data={data} existing={dialog.existing} onClose={() => setDialog(null)} onDone={() => { setDialog(null); reload(); }} />}
      {removing && (
        <ConfirmDialog title={`Delete column mask ${removing.name}`} message="The people it applies to will see the real values again." onClose={() => setRemoving(null)}
          run={async () => { await polSend("DELETE", `/data/column-masks/${removing.id}`); toast.success("Column mask deleted"); }} onDone={() => { setRemoving(null); reload(); }} />
      )}
    </PanelCard>
  );
}
