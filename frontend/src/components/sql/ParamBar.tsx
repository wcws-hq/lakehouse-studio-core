// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useRef, useState } from "react";
import { Plus, Settings, Trash2 } from "lucide-react";
import { api } from "@/app/lib";
import { Button, IconButton, Input, Popover, Select, Spinner, TextArea, cx } from "@/components/shell";
import { MultiSelect } from "./lists/MultiSelect";
import type { ExecResult, ParamMap, ParamType, ParamValue } from "./types";

type Props = {
  names: string[];
  params: ParamMap;
  onValue: (name: string, patch: Partial<ParamValue>) => void;
  onAdd: () => void;
  onRename: (from: string, to: string) => string | null;
  onRemove: (name: string) => void;
};

const TYPES: { value: ParamType; label: string }[] = [
  { value: "text", label: "Text" }, { value: "number", label: "Number" }, { value: "dropdown", label: "Dropdown list" },
  { value: "query", label: "Query based dropdown list" }, { value: "date", label: "Date" }, { value: "datetime", label: "Date and time" }, { value: "daterange", label: "Date range" },
];
const TEXTLIKE: ParamType[] = ["text", "number"];

type Choice = { value: string; label: string };
type SavedQueryRef = { id: string; name: string; statement: string; engine: string | null; parameters: ParamMap };

/** The choices of a query based dropdown: the saved query is run; one column is the value, with two the first is the label and the second the value. */
function useQueryChoices(queryId: string | null | undefined): { choices: Choice[]; loading: boolean; error: string | null } {
  const [state, setState] = useState<{ id: string; choices: Choice[]; error: string | null } | null>(null);
  useEffect(() => {
    if (!queryId) return;
    let cancelled = false;
    (async () => {
      const q = await api<SavedQueryRef>(`/api/queries/${queryId}`);
      const res = await api<ExecResult>("/api/sql/execute", { method: "POST", body: JSON.stringify({ statement: q.statement, engine: q.engine, params: q.parameters, row_limit: 1000, source: "Parameter options" }) });
      const at = res.columns.length > 1 ? 1 : 0;
      const seen = new Set<string>();
      const choices: Choice[] = [];
      for (const row of res.rows) {
        if (row[at] === null || row[at] === undefined) continue;
        const value = String(row[at]);
        if (seen.has(value)) continue;
        seen.add(value);
        choices.push({ value, label: at === 1 && row[0] !== null ? String(row[0]) : value });
      }
      if (!cancelled) setState({ id: queryId, choices, error: null });
    })().catch((e: Error) => { if (!cancelled) setState({ id: queryId, choices: [], error: e.message }); });
    return () => { cancelled = true; };
  }, [queryId]);
  const current = state && state.id === queryId ? state : null;
  return { choices: current?.choices ?? [], loading: !!queryId && current === null, error: current?.error ?? null };
}

function Control({ name, param, onValue }: { name: string; param: ParamValue; onValue: Props["onValue"] }) {
  const query = useQueryChoices(param.type === "query" ? param.query_id : null);
  const aria = `Value for ${name}`;
  switch (param.type) {
    case "dropdown":
    case "query": {
      if (param.type === "query" && !param.query_id) return <div className="flex h-8 items-center text-[var(--muted)]">Choose a query in the settings</div>;
      if (query.loading) return <div className="flex h-8 items-center gap-2 text-[var(--muted)]"><Spinner size={14} />Loading</div>;
      if (query.error) return <div role="alert" className="flex h-8 items-center text-[var(--err)]" title={query.error}>Could not load the options</div>;
      const choices = param.type === "query" ? query.choices : (param.options ?? []).map((o) => ({ value: o, label: o }));
      if (param.multiple) {
        return <MultiSelect label={name} ariaLabel={aria} variant="field" placeholder="Select values" options={choices.map((c) => ({ value: c.value, label: c.label, text: c.label }))}
          value={param.values ?? []} onChange={(values) => onValue(name, { values })} emptyText="This list has no values" />;
      }
      return <Select aria-label={aria} className="w-full" placeholder="Select a value" value={param.value || null} onChange={(value) => onValue(name, { value })}
        options={choices.map((c) => ({ value: c.value, label: c.label }))} />;
    }
    case "date": return <Input type="date" aria-label={aria} value={param.value} onChange={(e) => onValue(name, { value: e.target.value })} wrapperClassName="w-full" />;
    case "datetime": return <Input type="datetime-local" aria-label={aria} value={param.value} onChange={(e) => onValue(name, { value: e.target.value })} wrapperClassName="w-full" />;
    case "daterange":
      return (
        <div className="flex items-center gap-1">
          <Input type="date" aria-label={`Start of ${name}`} value={param.value} max={param.end || undefined} onChange={(e) => onValue(name, { value: e.target.value })} wrapperClassName="min-w-0 flex-1" />
          <span className="text-[var(--muted)]">to</span>
          <Input type="date" aria-label={`End of ${name}`} value={param.end ?? ""} min={param.value || undefined} onChange={(e) => onValue(name, { end: e.target.value })} wrapperClassName="min-w-0 flex-1" />
        </div>
      );
    default:
      return <Input aria-label={aria} value={param.value} onChange={(e) => onValue(name, { value: e.target.value })} wrapperClassName="w-full" placeholder={param.type === "number" ? "0" : ""} />;
  }
}

function Widget({ name, param, onValue, onRename, onRemove }: { name: string; param: ParamValue; onValue: Props["onValue"]; onRename: Props["onRename"]; onRemove: Props["onRemove"] }) {
  const [open, setOpen] = useState(false);
  const [draft, setDraft] = useState(name);
  const [error, setError] = useState<string | null>(null);
  const [choicesText, setChoicesText] = useState("");
  const [saved, setSaved] = useState<SavedQueryRef[] | null>(null);
  const gear = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    if (!open || param.type !== "query" || saved) return;
    let cancelled = false;
    api<{ items: SavedQueryRef[] }>("/api/queries?sort=name&direction=asc")
      .then((r) => { if (!cancelled) setSaved(r.items); })
      .catch(() => { if (!cancelled) setSaved([]); });
    return () => { cancelled = true; };
  }, [open, param.type, saved]);

  /** Applies the edited name; false (with the reason shown in the popover) when it is not a usable parameter name. */
  function commitName(): boolean {
    if (draft === name) return true;
    const err = onRename(name, draft);
    setError(err);
    return err === null;
  }

  /** Changing the kind of widget keeps the value only between text and number; every other kind needs a value of its own shape. */
  function retype(type: ParamType) {
    const keep = TEXTLIKE.includes(type) && TEXTLIKE.includes(param.type);
    onValue(name, { type, ...(keep ? {} : { value: "", end: "", values: [] }) });
  }

  const wide = param.type === "daterange";
  return (
    <div className="flex items-end">
      <div className={cx("rounded-lg border border-[var(--line)] bg-[var(--surface-2)] px-2 pb-2 pt-1", wide ? "w-[320px]" : "w-[188px]")}>
        <div className="flex h-6 items-center justify-between gap-1">
          <span className="mono truncate text-[12px] font-medium text-[var(--accent-3)]" title={wide ? `:${name}.min and :${name}.max` : `:${name}`}>:{name}</span>
          <IconButton ref={gear} label={`Edit parameter settings for ${name}`} icon={<Settings />} size="sm" active={open}
            onClick={() => { setDraft(name); setError(null); setChoicesText((param.options ?? []).join("\n")); setOpen((o) => !o); }} />
        </div>
        <Control name={name} param={param} onValue={onValue} />
      </div>
      <Popover anchorRef={gear} open={open} onClose={() => { if (commitName()) setOpen(false); }} align="start" className="w-[300px] p-3">
        <label className="block"><span className="mb-1 block font-medium">Parameter name</span>
          <Input value={draft} onChange={(e) => setDraft(e.target.value)} onKeyDown={(e) => { if (e.key === "Enter") commitName(); }} onBlur={commitName} wrapperClassName="w-full" invalid={!!error} /></label>
        {error && <div className="mt-1 text-[12px] text-[var(--err)]">{error}</div>}
        <div className="mt-3"><span className="mb-1 block font-medium">Parameter type</span>
          <Select aria-label="Parameter type" value={param.type} onChange={retype} options={TYPES} className="w-full" /></div>
        {param.type === "dropdown" && (
          <label className="mt-3 block"><span className="mb-1 block font-medium">Dropdown list values</span>
            <TextArea value={choicesText} rows={4} placeholder={"One value per line"} spellCheck={false} className="mono"
              onChange={(e) => {
                setChoicesText(e.target.value);
                const options = [...new Set(e.target.value.split("\n").map((l) => l.trim()).filter(Boolean))];
                onValue(name, { options, value: options.includes(param.value) ? param.value : "", values: (param.values ?? []).filter((v) => options.includes(v)) });
              }} /></label>
        )}
        {param.type === "query" && (
          <div className="mt-3"><span className="mb-1 block font-medium">Query</span>
            {saved === null ? <div className="flex items-center gap-2 text-[var(--muted)]"><Spinner size={14} />Loading</div> : (
              <Select aria-label="Query that provides the values" value={param.query_id ?? null} placeholder="Select a query" className="w-full"
                onChange={(id) => onValue(name, { query_id: id, value: "", values: [] })} options={saved.map((q) => ({ value: q.id, label: q.name }))} />
            )}
            <div className="mt-1 text-[12px] text-[var(--muted)]">One column gives the values; with two columns the first is the label and the second the value.</div>
          </div>
        )}
        {(param.type === "dropdown" || param.type === "query") && (
          <label className="mt-3 flex cursor-pointer items-center gap-2">
            <input type="checkbox" checked={!!param.multiple} onChange={(e) => onValue(name, { multiple: e.target.checked, value: "", values: [] })} className="size-4" />
            <span>Allow multiple values (use with IN (:{name}))</span>
          </label>
        )}
        {param.type === "daterange" && <div className="mt-3 text-[12px] text-[var(--muted)]">Use <span className="mono">:{name}.min</span> and <span className="mono">:{name}.max</span> in the SQL.</div>}
        <Button variant="danger" className="mt-3 w-full" icon={<Trash2 />} onClick={() => { setOpen(false); onRemove(name); }}>Remove parameter</Button>
      </Popover>
    </div>
  );
}

/** Parameter widgets (one per :name in the SQL) and the Add parameter button, shown between the editor and the output. */
export default function ParamBar({ names, params, onValue, onAdd, onRename, onRemove }: Props) {
  return (
    <div className={cx("flex shrink-0 flex-wrap items-end gap-x-3 gap-y-2 border-t border-[var(--divider)] bg-[var(--surface-1)] px-3", names.length === 0 ? "py-1.5" : "py-2.5")} aria-label="Query parameters">
      {names.map((n) => (
        <Widget key={n} name={n} param={params[n] ?? { type: "text", value: "" }} onValue={onValue} onRename={onRename} onRemove={onRemove} />
      ))}
      <Button size="sm" variant="ghost" icon={<Plus />} onClick={onAdd}>Add parameter</Button>
    </div>
  );
}
