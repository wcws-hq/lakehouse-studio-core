// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { MoreVertical, Plus } from "lucide-react";
import { useState } from "react";
import { Badge, Button, Dialog, EmptyState, Field, IconButton, Input, Menu, Table, TextArea, toast } from "@/components/shell";
import ConditionEditor, { EMPTY_CONDITION } from "./ConditionEditor";
import { describeCondition, polSend, withEngine, type Condition, type RowFilter, type TablePolicies } from "./api";
import { ConfirmDialog } from "../DropDialog";
import { PanelCard } from "../kit";
import { useSubmit } from "../ui";

function FilterDialog({ fqn, data, existing, onClose, onDone }: { fqn: string; data: TablePolicies; existing: RowFilter | null; onClose: () => void; onDone: () => void }) {
  const [name, setName] = useState(existing?.name ?? "");
  const [predicate, setPredicate] = useState(existing?.predicate ?? "");
  const [description, setDescription] = useState(existing?.description ?? "");
  const [condition, setCondition] = useState<Condition>(existing?.condition ?? { ...EMPTY_CONDITION, mode: "exempt" });

  const { busy, submit } = useSubmit(async () => {
    const body = withEngine({ name, fqn, predicate, description, condition, enabled: existing?.enabled ?? true });
    if (existing) await polSend("PUT", `/data/row-filters/${existing.id}`, body);
    else await polSend("POST", "/data/row-filters", body);
    toast.success(existing ? "Row filter saved" : "Row filter added");
    onDone();
  });

  return (
    <Dialog title={existing ? "Edit row filter" : "Add row filter"} width={640} onClose={onClose}
      description="Rows that do not satisfy the predicate are removed from every query by the people the filter applies to." footer={<>
        <Button onClick={onClose}>Cancel</Button>
        <Button variant="primary" loading={busy} disabled={!name.trim() || !predicate.trim()} onClick={submit}>{existing ? "Save" : "Add filter"}</Button>
      </>}>
      <div className="flex flex-col gap-4 pb-2">
        <Field label="Name" required><Input autoFocus value={name} onChange={(e) => setName(e.target.value)} wrapperClassName="w-full" placeholder="Viewers see EU rows" /></Field>
        <Field label="Predicate" required hint="A SQL condition over this table's columns. is_account_group_member('group') and current_user() are available.">
          <TextArea value={predicate} onChange={(e) => setPredicate(e.target.value)} className="font-mono" rows={3} placeholder="region = 'EU' OR is_account_group_member('sales')" />
        </Field>
        <Field label="Description"><Input value={description} onChange={(e) => setDescription(e.target.value)} wrapperClassName="w-full" /></Field>
        <ConditionEditor value={condition} onChange={setCondition} principals={data.principals} />
      </div>
    </Dialog>
  );
}

export default function RowFilters({ fqn, data, reload }: { fqn: string; data: TablePolicies; reload: () => void }) {
  const [dialog, setDialog] = useState<{ existing: RowFilter | null } | null>(null);
  const [removing, setRemoving] = useState<RowFilter | null>(null);

  async function toggle(f: RowFilter) {
    try {
      await polSend("PUT", `/data/row-filters/${f.id}`, withEngine({ name: f.name, fqn: f.fqn, predicate: f.predicate, description: f.description, condition: f.condition, enabled: !f.enabled }));
      toast.success(f.enabled ? "Row filter disabled" : "Row filter enabled");
      reload();
    } catch (e) {
      toast.error(e);
    }
  }
  return (
    <PanelCard title="Row filters" description="Limit which rows each principal can read."
      actions={<Button size="sm" icon={<Plus />} onClick={() => setDialog({ existing: null })}>Add row filter</Button>}>
      {data.row_filters.length === 0 ? (
        <EmptyState compact art="list" title="No row filters on this table" description="Everyone with SELECT sees every row." />
      ) : (
        <Table rows={data.row_filters} rowKey={(f) => f.id} columns={[
          { key: "name", header: "Name", width: "22%", cell: (f) => <span className="font-medium" title={f.name}>{f.name}</span> },
          { key: "predicate", header: "Predicate", cell: (f) => <code className="text-[12px]" title={f.predicate}>{f.predicate}</code> },
          { key: "who", header: "Applies to", width: "28%", cell: (f) => <span title={describeCondition(f.condition)}>{describeCondition(f.condition)}</span> },
          { key: "state", header: "Status", width: "104px", cell: (f) => (
            <button type="button" aria-label={`${f.enabled ? "Disable" : "Enable"} ${f.name}`} onClick={() => toggle(f)}>
              <Badge tone={f.enabled ? "ok" : "neutral"} dot>{f.enabled ? "Enabled" : "Disabled"}</Badge>
            </button>
          ) },
          { key: "actions", header: "", width: "48px", align: "right", cell: (f) => (
            <Menu align="end" trigger={<IconButton label={`Actions for ${f.name}`} icon={<MoreVertical />} size="sm" />} items={[
              { label: "Edit", onSelect: () => setDialog({ existing: f }) },
              { label: "Delete", danger: true, onSelect: () => setRemoving(f) },
            ]} />
          ) },
        ]} />
      )}
      {dialog && <FilterDialog fqn={fqn} data={data} existing={dialog.existing} onClose={() => setDialog(null)} onDone={() => { setDialog(null); reload(); }} />}
      {removing && (
        <ConfirmDialog title={`Delete row filter ${removing.name}`} message="The people it applies to will see every row of this table again." onClose={() => setRemoving(null)}
          run={async () => { await polSend("DELETE", `/data/row-filters/${removing.id}`); toast.success("Row filter deleted"); }} onDone={() => { setRemoving(null); reload(); }} />
      )}
    </PanelCard>
  );
}
