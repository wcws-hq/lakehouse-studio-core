// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useMemo, useState } from "react";
import { ArrowLeft, BadgeCheck, FileCode2, MessageCircleQuestion, Pencil, Plus, Table2, Trash2, X } from "lucide-react";
import { Badge, Button, EmptyState, IconButton, IconTile, Input, SearchInput, Select, Skeleton, Table, Tabs, TextArea, toast, cx, type Column } from "@/components/shell";
import { Check, ErrorBanner, useFetch } from "@/components/admin/ui";
import { DataGrid } from "@/components/grid";
import { useAiStatus } from "../useAiStatus";
import ConnectDataDialog from "./ConnectDataDialog";
import ExampleDialog from "./ExampleDialog";
import { JoinsSection, SqlExpressionsSection } from "./KnowledgeEditors";
import { canEditSpace, patchSpace, useSave } from "./spaceApi";
import type { VyxSpace, TableDetail } from "./types";
import { tableKey } from "./types";
import { Heading, ListRow } from "./ui";

export type ConfigTab = "about" | "sources" | "instructions" | "examples";
const TABS = [{ value: "about", label: "About" }, { value: "sources", label: "Sources" }, { value: "instructions", label: "Instructions" }, { value: "examples", label: "Examples" }] as const;

type TabProps = { space: VyxSpace; onSpace: (s: VyxSpace) => void; editable: boolean };

// ---------- About ----------

function AboutTab({ space, onSpace, editable }: TabProps) {
  const status = useAiStatus();
  const [editing, setEditing] = useState<"description" | "questions" | "space" | null>(null);
  const { busy, save } = useSave(onSpace);
  const [description, setDescription] = useState(space.description);
  const [questions, setQuestions] = useState(space.sample_questions);
  const [name, setName] = useState(space.name);
  const [domain, setDomain] = useState(space.domain);
  const [tags, setTags] = useState(space.tags.join(", "));
  const [model, setModel] = useState(space.model ?? "");
  const [rowLimit, setRowLimit] = useState(String(space.row_limit));
  const [summarize, setSummarize] = useState(space.summarize);
  const [shareGroups, setShareGroups] = useState(space.share_groups);
  const [allowWrites, setAllowWrites] = useState(space.allow_writes);
  const aliases = status.data?.models.map((m) => m.alias) ?? [];

  const begin = (what: typeof editing) => {
    setDescription(space.description); setQuestions(space.sample_questions); setName(space.name); setDomain(space.domain); setTags(space.tags.join(", "));
    setModel(space.model ?? ""); setRowLimit(String(space.row_limit)); setSummarize(space.summarize); setShareGroups(space.share_groups); setAllowWrites(space.allow_writes);
    setEditing(what);
  };
  const done = async (body: Record<string, unknown>, saved: string) => { if (await save(space, body, saved)) setEditing(null); };
  const limit = Number(rowLimit);
  const limitOk = rowLimit.trim() !== "" && Number.isInteger(limit) && limit >= 1 && limit <= 10000;
  const pencil = (what: typeof editing, label: string) => editable && editing !== what && <IconButton size="sm" label={label} icon={<Pencil />} onClick={() => begin(what)} />;
  const actions = (onSave: () => void, disabled = false) => (
    <div className="mt-3 flex gap-2"><Button variant="primary" loading={busy} disabled={disabled} onClick={onSave}>Save</Button><Button onClick={() => setEditing(null)}>Cancel</Button></div>
  );
  const dt = "text-[var(--muted)] leading-8";
  const label = "mb-1 block font-medium";

  return (
    <div className="space-y-6">
      <section>
        <Heading title="Description" action={pencil("description", "Edit description")} />
        {editing === "description" ? (
          <div className="mt-2"><TextArea value={description} onChange={(e) => setDescription(e.target.value)} rows={4} maxLength={1000} aria-label="Description" autoFocus />{actions(() => done({ description: description.trim() }, "Description saved"))}</div>
        ) : <p className="mt-2 whitespace-pre-wrap break-words">{space.description || <span className="text-[var(--muted)]">No description yet.</span>}</p>}
      </section>

      <section className="border-t border-[var(--divider)] pt-6">
        <Heading title="Common questions" action={pencil("questions", "Edit common questions")} />
        {editing === "questions" ? (
          <div className="mt-2 space-y-2">
            {questions.map((q, i) => (
              <div key={i} className="flex gap-2">
                <Input value={q} maxLength={500} aria-label={`Question ${i + 1}`} wrapperClassName="min-w-0 flex-1" onChange={(e) => setQuestions(questions.map((x, j) => (j === i ? e.target.value : x)))} />
                <IconButton label="Remove question" icon={<Trash2 />} onClick={() => setQuestions(questions.filter((_, j) => j !== i))} />
              </div>
            ))}
            {questions.length < 12 && <Button icon={<Plus />} onClick={() => setQuestions([...questions, ""])}>Add question</Button>}
            {actions(() => done({ sample_questions: questions.map((q) => q.trim()).filter(Boolean) }, "Common questions saved"))}
          </div>
        ) : space.sample_questions.length === 0 ? <p className="mt-2 text-[var(--muted)]">No common questions yet. They appear as shortcuts in an empty chat.</p> : (
          <ul className="mt-2 space-y-2">{space.sample_questions.map((q) => (
            <li key={q} className="flex items-center gap-2.5 rounded-lg border border-[var(--divider)] bg-[var(--surface-2)] px-3 py-2"><IconTile icon={<MessageCircleQuestion />} hue="violet" size="xs" /><span className="min-w-0 break-words">{q}</span></li>
          ))}</ul>
        )}
      </section>

      <section className="border-t border-[var(--divider)] pt-6">
        <Heading title="About this space" action={pencil("space", "Edit space details")} />
        {editing === "space" ? (
          <div className="mt-3 space-y-3">
            <label className="block"><span className={label}>Name</span><Input value={name} maxLength={120} onChange={(e) => setName(e.target.value)} wrapperClassName="w-full" /></label>
            <label className="block"><span className={label}>Domain</span><Input value={domain} maxLength={80} onChange={(e) => setDomain(e.target.value)} placeholder="For example Finance" wrapperClassName="w-full" /></label>
            <label className="block"><span className={label}>Tags</span><Input value={tags} onChange={(e) => setTags(e.target.value)} placeholder="Comma separated" wrapperClassName="w-full" /></label>
            <div><span className={label}>Model</span>
              <Select className="w-full" aria-label="Model" value={model} onChange={setModel}
                options={[{ value: "", label: "Routed default (Vyx route)" }, ...aliases.map((a) => ({ value: a, label: a })), ...(model && !aliases.includes(model) ? [{ value: model, label: `${model} (not configured)` }] : [])]} />
              <p className="mt-1 text-[12px] text-[var(--muted)]">Pin one gateway endpoint, or follow the Vyx route set on the Model routing page, fallbacks included.</p></div>
            <label className="block"><span className={label}>Row limit</span>
              <Input type="number" min={1} max={10000} step={1} value={rowLimit} onChange={(e) => setRowLimit(e.target.value)} aria-invalid={!limitOk} invalid={!limitOk} wrapperClassName="w-[140px]" />
              <span className={cx("mt-1 block text-[12px]", limitOk ? "text-[var(--muted)]" : "text-[var(--err)]")}>{limitOk ? "Most rows a query returns, from 1 to 10,000." : "Enter a whole number from 1 to 10,000."}</span></label>
            <Check checked={summarize} onChange={setSummarize}>Write a plain-language answer from each result (one extra model call per question)</Check>
            <div>
              <Check checked={shareGroups} onChange={setShareGroups} disabled={space.access !== "CAN_MANAGE" && !space.share_groups}>Tell the model which groups the person asking belongs to{space.access !== "CAN_MANAGE" && !space.share_groups ? " (needs Can Manage)" : ""}</Check>
              <p className="mt-1 text-[12px] text-[var(--muted)]">Lets instructions say things like &quot;for the finance group, use net revenue&quot;. Group names go to the model provider with the question, so leave this off for external providers you do not want to see them.</p>
            </div>
            <div>
              <Check checked={allowWrites} onChange={setAllowWrites} disabled={space.access !== "CAN_MANAGE" && !space.allow_writes}>Allow statements that change data{space.access !== "CAN_MANAGE" && !space.allow_writes ? " (needs Can Manage)" : ""}</Check>
              {allowWrites && <p className="mt-1.5 rounded-lg border border-[var(--accent-5-line)] bg-[var(--warn-bg)] px-3 py-2 text-[12px] text-[var(--warn)]">Off by default. When on, Vyx may run INSERT, UPDATE, DELETE and CREATE TABLE or VIEW against the tables of this space when a question asks for it. DROP, ALTER and file access stay blocked.</p>}
            </div>
            {actions(() => done({
              name: name.trim(), domain: domain.trim(), tags: tags.split(",").map((t) => t.trim()).filter(Boolean), row_limit: limit, summarize, share_groups: shareGroups, allow_writes: allowWrites,
              ...(model !== (space.model ?? "") ? (model ? { model } : { clear_model: true }) : {}),
            }, "Space details saved"), !name.trim() || !limitOk)}
          </div>
        ) : (
          <dl className="mt-2 grid grid-cols-[96px_1fr] items-center gap-x-3">
            <dt className={dt}>Name</dt><dd className="min-w-0 break-words">{space.name}</dd>
            <dt className={dt}>Owner</dt><dd className="min-w-0 break-words">{space.owner}</dd>
            <dt className={dt}>Space ID</dt><dd className="mono break-all text-[12px]">{space.id}</dd>
            <dt className={dt}>Engine</dt><dd><Badge tone="cyan" dot>{space.engine}</Badge></dd>
            <dt className={dt}>Domain</dt><dd className="min-w-0 break-words">{space.domain || <span className="text-[var(--muted)]">None</span>}</dd>
            <dt className={dt}>Tags</dt>
            <dd className="flex flex-wrap gap-1">{space.tags.length ? space.tags.map((t) => <Badge key={t}>{t}</Badge>) : <span className="text-[var(--muted)]">None</span>}</dd>
            <dt className={dt}>Model</dt><dd className="min-w-0 break-words">{space.model ?? "Routed default"}</dd>
            <dt className={dt}>Row limit</dt><dd className="tnum">{space.row_limit.toLocaleString()}</dd>
            <dt className={dt}>Answers</dt><dd>{space.summarize ? "Plain-language summary" : "Result only"}</dd>
            <dt className={dt}>Groups</dt><dd>{space.share_groups ? "Sent to the model" : "Not sent"}</dd>
            <dt className={dt}>Data changes</dt><dd>{space.allow_writes ? <Badge tone="warn">Allowed</Badge> : <Badge tone="ok">Blocked</Badge>}</dd>
          </dl>
        )}
      </section>
    </div>
  );
}

// ---------- Sources ----------

type AvailableTable = { schema: string; name: string; type: "TABLE" | "VIEW" };

function TableDetailView({ space, schema, name, onBack, onRemove, editable }: { space: VyxSpace; schema: string; name: string; onBack: () => void; onRemove: () => void; editable: boolean }) {
  const [tab, setTab] = useState<"overview" | "sample">("overview");
  const detail = useFetch<TableDetail>(`/api/vyx/spaces/${space.id}/tables/${encodeURIComponent(schema)}/${encodeURIComponent(name)}`);
  const columns: Column<TableDetail["columns"][number]>[] = [
    { key: "name", header: "Column", cell: (c) => <span className="font-medium" title={c.name}>{c.name}</span> },
    { key: "type", header: "Type", width: "130px", cell: (c) => <Badge className="mono">{c.type}</Badge> },
  ];
  return (
    <div>
      <div className="flex items-center gap-2">
        <IconButton size="sm" label="Back to sources" icon={<ArrowLeft />} onClick={onBack} />
        <IconTile icon={<Table2 />} hue="blue" size="sm" />
        <h3 className="min-w-0 truncate text-[16px] font-semibold leading-6" title={`${schema}.${name}`}>{name}</h3>
        <Badge className="ml-auto">{schema}</Badge>
      </div>
      <Tabs className="mt-3" tabs={[{ value: "overview", label: "Overview" }, { value: "sample", label: "Sample data" }]} value={tab} onChange={setTab} />
      {detail.error && <div className="mt-3"><ErrorBanner>{detail.error}</ErrorBanner></div>}
      {!detail.data && !detail.error && <div className="mt-4 space-y-2"><Skeleton className="h-8" /><Skeleton className="h-8" /><Skeleton className="h-8" /></div>}
      {detail.data && tab === "overview" && (
        <div className="mt-4">
          <h4 className="mb-1 text-[12px] font-semibold uppercase tracking-wide text-[var(--muted)]">Columns ({detail.data.columns.length})</h4>
          <Table columns={columns} rows={detail.data.columns} rowKey={(c) => c.name} />
          {editable && space.tables.length > 1 && <Button variant="danger" className="mt-4" onClick={onRemove}>Remove from this space</Button>}
        </div>
      )}
      {detail.data && tab === "sample" && (
        <div className="mt-4 overflow-hidden rounded-lg border border-[var(--divider)]">
          {detail.data.sample.rows.length === 0
            ? <div className="px-3 py-6 text-center text-[var(--muted)]">This table has no rows.</div>
            : <DataGrid columns={detail.data.sample.columns.map((c) => ({ name: c }))} rows={detail.data.sample.rows} maxHeight={360} toolbar={false} download={false} footer={false} />}
        </div>
      )}
    </div>
  );
}

function SourcesTab({ space, onSpace, editable }: TabProps) {
  const [filter, setFilter] = useState("");
  const [kind, setKind] = useState<"all" | "TABLE" | "VIEW">("all");
  const [adding, setAdding] = useState(false);
  const [open, setOpen] = useState<[string, string] | null>(null);
  const available = useFetch<{ items: AvailableTable[] }>(`/api/vyx/tables?engine=${encodeURIComponent(space.engine)}`);
  const typeOf = useMemo(() => new Map((available.data?.items ?? []).map((t) => [tableKey(t.schema, t.name), t.type])), [available.data]);

  const list = space.tables.filter(([s, t]) => {
    if (kind !== "all" && typeOf.get(tableKey(s, t)) !== kind) return false;
    return tableKey(s, t).toLowerCase().includes(filter.toLowerCase());
  });

  async function setTables(tables: [string, string][], saved: string) {
    onSpace(await patchSpace(space.id, { tables }));
    toast.success(saved);
  }

  if (open) {
    return <TableDetailView space={space} schema={open[0]} name={open[1]} editable={editable} onBack={() => setOpen(null)}
      onRemove={() => { void setTables(space.tables.filter(([s, t]) => !(s === open[0] && t === open[1])), "Table removed").then(() => setOpen(null)).catch(() => undefined); }} />;
  }
  return (
    <div>
      <Heading title="Sources" subtitle="Connect the data and knowledge your space can use." action={editable && <Button icon={<Plus />} onClick={() => setAdding(true)}>Add table</Button>} />
      <div className="mt-4 flex gap-2">
        <SearchInput value={filter} onValueChange={setFilter} placeholder="Filter" aria-label="Filter sources" wrapperClassName="min-w-0 flex-1" />
        <Select aria-label="Kind" className="w-[130px]" value={kind} onChange={setKind}
          options={[{ value: "all", label: `All (${space.tables.length})` }, { value: "TABLE", label: "Tables" }, { value: "VIEW", label: "Views" }]} />
      </div>
      <ul className="mt-3 space-y-2">
        {list.map(([s, t]) => (
          <ListRow key={tableKey(s, t)} icon={<Table2 />} hue={typeOf.get(tableKey(s, t)) === "VIEW" ? "cyan" : "blue"} onClick={() => setOpen([s, t])}
            action={<IconButton size="sm" label={`Open ${t}`} icon={<Pencil />} onClick={() => setOpen([s, t])} />}>
            <span className="block truncate font-medium">{t}</span><span className="block truncate text-[12px] text-[var(--muted)]">{s}</span>
          </ListRow>
        ))}
      </ul>
      {list.length === 0 && <EmptyState compact art="data" title={space.tables.length === 0 ? "No tables yet" : "No sources match that filter"} />}
      {adding && (
        <ConnectDataDialog title="Select an asset" intro={`Select tables from ${space.engine}. Tick the ones this space may query.`} confirmLabel="Confirm" lockedEngine={space.engine}
          initial={space.tables.map(([s, t]) => tableKey(s, t))} onClose={() => setAdding(false)}
          onConfirm={async (_engine, tables) => { await setTables(tables, "Tables updated"); setAdding(false); }} />
      )}
    </div>
  );
}

// ---------- Instructions ----------

function InstructionsTab({ space, onSpace, editable }: TabProps) {
  const [text, setText] = useState(space.instructions);
  const { busy, save } = useSave(onSpace);
  // eslint-disable-next-line react-hooks/set-state-in-effect
  useEffect(() => setText(space.instructions), [space.instructions]);
  const dirty = text !== space.instructions;
  return (
    <div>
      <Heading title="General instructions" subtitle="Add general instructions on how you want this Vyx space to behave. They are sent with every question." />
      <TextArea value={text} onChange={(e) => setText(e.target.value)} readOnly={!editable} maxLength={8000} aria-label="General instructions" spellCheck={false}
        placeholder="For example: revenue is quantity * unit_price. The fiscal year starts in February."
        className="mono mt-3 h-[200px] text-[13px] leading-[18px]" />
      {editable && <div className="mt-3 flex justify-end"><Button variant="primary" disabled={!dirty} loading={busy} onClick={() => { void save(space, { instructions: text }, "Instructions saved"); }}>Save</Button></div>}
      <SqlExpressionsSection space={space} onSpace={onSpace} editable={editable} />
      <JoinsSection space={space} onSpace={onSpace} editable={editable} />
    </div>
  );
}

function ExamplesTab({ space, onSpace, editable }: TabProps) {
  const [filter, setFilter] = useState("");
  const [dialog, setDialog] = useState<number | "new" | null>(null);
  const list = space.example_sqls.map((e, i) => ({ e, i })).filter(({ e }) => (e.question + e.sql).toLowerCase().includes(filter.toLowerCase()));
  return (
    <div>
      <Heading title="Examples" subtitle="Teach your space how to answer questions with curated examples." action={editable && <Button icon={<Plus />} disabled={space.example_sqls.length >= 20} onClick={() => setDialog("new")}>Add</Button>} />
      <SearchInput value={filter} onValueChange={setFilter} placeholder="Search examples" aria-label="Search examples" wrapperClassName="mt-4 w-full" />
      <ul className="mt-3 space-y-2">
        {list.map(({ e, i }) => (
          <ListRow key={i} icon={<FileCode2 />} hue="violet" onClick={() => setDialog(i)} action={editable && <IconButton size="sm" label="Edit example" icon={<Pencil />} onClick={() => setDialog(i)} />}>
            <span className="flex items-center gap-2"><span className="truncate font-medium">{e.question}</span>
              <Badge tone="info" icon={<BadgeCheck />}>Trusted</Badge>
              {!!e.parameters?.length && <span className="shrink-0 text-[12px] text-[var(--muted)]">{e.parameters.length} parameter{e.parameters.length === 1 ? "" : "s"}</span>}</span>
            <span className="mono mt-0.5 block truncate text-[12px] text-[var(--muted)]">{e.sql.replace(/\s+/g, " ")}</span>
            {e.usage_guidance && <span className="mt-0.5 block truncate text-[12px] text-[var(--muted)]">{e.usage_guidance}</span>}
          </ListRow>
        ))}
      </ul>
      {list.length === 0 && <EmptyState compact art="list" title={space.example_sqls.length === 0 ? "No examples yet" : "No examples match that search"}
        description={space.example_sqls.length === 0 ? "Save good answers from a chat or add a question with its SQL." : undefined} />}
      {dialog !== null && <ExampleDialog space={space} index={dialog === "new" ? null : dialog} editable={editable} onSpace={onSpace} onClose={() => setDialog(null)} />}
    </div>
  );
}

// ---------- Panel ----------

export default function ConfigurePanel({ space, tab, onTab, onClose, onSpace }: { space: VyxSpace; tab: ConfigTab; onTab: (t: ConfigTab) => void; onClose: () => void; onSpace: (s: VyxSpace) => void }) {
  const editable = canEditSpace(space);
  const props = { space, onSpace, editable };
  return (
    <aside aria-label="Configure space" className="flex w-[480px] shrink-0 flex-col overflow-hidden rounded-xl border border-[var(--line)] bg-[var(--surface-1)] shadow-[var(--shadow-card)]">
      <div className="shrink-0 px-4 pt-3">
        <Tabs tabs={[...TABS]} value={tab} onChange={onTab} trailing={<IconButton label="Close" icon={<X />} onClick={onClose} />} />
      </div>
      <div className="min-h-0 flex-1 overflow-auto px-4 pb-4 pt-5">
        {tab === "about" && <AboutTab {...props} />}
        {tab === "sources" && <SourcesTab {...props} />}
        {tab === "instructions" && <InstructionsTab {...props} />}
        {tab === "examples" && <ExamplesTab {...props} />}
      </div>
    </aside>
  );
}
