// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useMemo, useRef, useState } from "react";
import { CircleAlert, Crosshair, Pencil } from "lucide-react";
import { Badge, Button, EmptyState, IconButton, SearchInput, cx } from "@/components/shell";
import { Segmented } from "@/components/ml/ui";
import { CONFIDENCE_HIGH, ConfidenceBar, JsonBlock, Notice, StatusChip, fmtPct } from "../ui";
import type { Citation, ConfigVersion, ExtractionSchema, FieldResult, FieldSpec } from "../types";
import { useViewer } from "./context";
import { useResource } from "./data";
import { CitationList, ConfidenceBreakdown } from "./Evidence";
import { ArrayEditor, FieldEditor, type ColumnSpec } from "./FieldEditor";
import { ResultGate } from "./ResultGate";
import { fieldValue, formatValue, snippet } from "./model";

type ItemRow = { values: Record<string, unknown>; raw: Record<string, unknown>; confidence: number | null; citations: Citation[] };
type Filter = "all" | "attention" | "edited";

/** The rows of an array field: the extracted rows, or the rows a person corrected them to. Null for a field that is not a table. */
function itemRows(f: FieldResult, edited: boolean, editedValue: unknown): ItemRow[] | null {
  if (edited && Array.isArray(editedValue)) {
    return editedValue.map((v) => ({ values: (v && typeof v === "object" ? v : { value: v }) as Record<string, unknown>, raw: {}, confidence: null, citations: [] }));
  }
  return f.items ? f.items.map((it) => ({ values: it.values, raw: it.raw, confidence: it.confidence, citations: it.citations })) : null;
}

function columnsFor(spec: FieldSpec | undefined, rows: ItemRow[]): ColumnSpec[] {
  if (spec && spec.fields.length > 0) return spec.fields.map((s) => ({ name: s.name, type: s.type, options: s.enum }));
  const keys: string[] = [];
  for (const r of rows) for (const k of Object.keys(r.values)) if (!keys.includes(k)) keys.push(k);
  return keys.map((name) => ({ name, type: "string", options: null }));
}

/** The citation of a row that quotes the text of one cell, or -1: it lets a cell be marked on the page. */
function cellCitation(r: ItemRow, col: string): number {
  const text = formatValue(r.raw[col] ?? r.values[col]).trim();
  return text.length < 2 ? -1 : r.citations.findIndex((c) => c.quote.includes(text));
}

function ValueText({ f, value, edited }: { f: FieldResult; value: unknown; edited: boolean }) {
  if (value === null || value === undefined || value === "") return <span className="italic text-[var(--faint)]">{f.status === "missing" ? "No value was found" : "No value"}</span>;
  const text = formatValue(value);
  if (typeof value === "object") return <code className="break-all font-mono text-[12px]">{text}</code>;
  const title = !edited && typeof f.value === "string" && f.value !== text ? `As written: ${f.value}` : undefined;
  return <span title={title} className="break-words">{text}</span>;
}

function ItemsTable({ rows, columns, name, item, onSelect }: { rows: ItemRow[]; columns: ColumnSpec[]; name: string; item: number | null; onSelect: (item: number, cite: number | null) => void }) {
  if (rows.length === 0) return <p className="text-[13px] italic text-[var(--faint)]">No rows were found.</p>;
  return (
    <div className="overflow-auto rounded-lg border border-[var(--line)]">
      <table className="w-full border-collapse text-[13px]">
        <thead>
          <tr>
            <th scope="col" className="w-10 border-b border-[var(--line)] bg-[var(--surface-3)] px-2 py-1.5 text-left text-[12px] font-semibold text-[var(--muted)]">#</th>
            {columns.map((c) => <th key={c.name} scope="col" className="whitespace-nowrap border-b border-[var(--line)] bg-[var(--surface-3)] px-2 py-1.5 text-left text-[12px] font-semibold text-[var(--muted)]">{c.name}</th>)}
            <th scope="col" className="border-b border-[var(--line)] bg-[var(--surface-3)] px-2 py-1.5 text-right text-[12px] font-semibold text-[var(--muted)]">Confidence</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((r, i) => (
            <tr key={i} aria-selected={item === i} onClick={() => onSelect(i, null)} className={cx("cursor-pointer hover:bg-[var(--hover)]", item === i && "bg-[var(--selected)]")}>
              <td className="border-b border-[var(--divider)] px-2 py-1 align-top">
                <button type="button" aria-label={`Row ${i + 1} of ${name}`} aria-pressed={item === i} onClick={(e) => { e.stopPropagation(); onSelect(i, null); }} className="cursor-pointer rounded px-1 text-[12px] tabular-nums text-[var(--muted)] hover:text-[var(--text)]">{i + 1}</button>
              </td>
              {columns.map((c) => {
                const cite = cellCitation(r, c.name);
                const raw = formatValue(r.raw[c.name]);
                const text = formatValue(r.values[c.name]);
                return (
                  <td key={c.name} className="border-b border-[var(--divider)] px-2 py-1 align-top">
                    <button type="button" disabled={cite < 0} onClick={(e) => { e.stopPropagation(); onSelect(i, cite); }} title={[raw && raw !== text ? `As written: ${raw}` : "", cite >= 0 ? "Show this cell on the page" : ""].filter(Boolean).join(". ") || undefined}
                      className={cx("inline-flex items-center gap-1 break-words text-left", cite >= 0 ? "cursor-pointer hover:text-[var(--accent-text)]" : "cursor-default")}>
                      {text || <span className="text-[var(--faint)]">-</span>}
                      {cite >= 0 && <Crosshair size={11} aria-hidden className="shrink-0 text-[var(--accent-text)]" />}
                    </button>
                  </td>
                );
              })}
              <td className="border-b border-[var(--divider)] px-2 py-1 text-right align-top"><ConfidenceBar value={r.confidence} compact label={`Confidence of row ${i + 1}`} /></td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function FieldRow({ name, f, spec, edited, editedValue, selected, item, editing, canCorrect, onSelect, onEdit, onSave }: {
  name: string; f: FieldResult; spec: FieldSpec | undefined; edited: boolean; editedValue: unknown; selected: boolean; item: number | null; editing: boolean; canCorrect: boolean;
  onSelect: (name: string, item?: number | null, cite?: number | null) => void; onEdit: (name: string | null) => void; onSave: (name: string, value: unknown) => Promise<void>;
}) {
  const value = edited ? editedValue : fieldValue(f);
  const rows = itemRows(f, edited, editedValue);
  const columns = rows ? columnsFor(spec, rows) : [];
  const required = spec?.required === true;
  return (
    <li data-field={name} className={cx("border-b border-[var(--divider)]", selected && "bg-[var(--selected)] shadow-[inset_2px_0_0_var(--accent)]")}>
      <div className="flex items-start gap-2 px-3 py-2.5">
        <button type="button" aria-pressed={selected} onClick={() => onSelect(name)} className="min-w-0 flex-1 cursor-pointer text-left">
          <span className="flex flex-wrap items-center gap-x-2 gap-y-1">
            <span className="font-medium">{name}</span>
            {required && <span title="Required" aria-label="required" className="text-[var(--err)]">*</span>}
            <span className="text-[11px] text-[var(--faint)]">{f.type}</span>
            <StatusChip status={f.status} />
            {edited && <Badge tone="violet" icon={<Pencil />}>Edited</Badge>}
          </span>
          {!editing && !rows && <span className="mt-0.5 block text-[13px]"><ValueText f={f} value={value} edited={edited} /></span>}
        </button>
        <div className="flex shrink-0 items-center gap-0.5">
          <ConfidenceBreakdown value={f.confidence} components={f.confidence_components} label={name} />
          {canCorrect && !editing && <IconButton label={`Edit ${name}`} icon={<Pencil />} size="sm" onClick={() => { onSelect(name); onEdit(name); }} />}
        </div>
      </div>
      {editing && (
        <div className="px-3 pb-3">
          {rows ? (
            <ArrayEditor columns={columns} rows={rows.map((r) => r.values)} label={name} onSave={(v) => onSave(name, v)} onCancel={() => onEdit(null)} />
          ) : (
            <FieldEditor type={f.type} spec={spec} initial={value} label={`Value of ${name}`} onSave={(v) => onSave(name, v)} onCancel={() => onEdit(null)} />
          )}
        </div>
      )}
      {!editing && rows && <div className="px-3 pb-3"><ItemsTable rows={rows} columns={columns} name={name} item={selected ? item : null} onSelect={(i, c) => onSelect(name, i, c)} /></div>}
      {f.validation_errors.length > 0 && (
        <ul className="m-0 flex list-none flex-col gap-1 px-3 pb-2.5 pt-0">
          {f.validation_errors.map((e, i) => (
            <li key={i} className="flex items-start gap-1.5 text-[12px] text-[var(--err)]"><CircleAlert size={13} className="mt-0.5 shrink-0" aria-hidden /><span className="min-w-0 break-words">{e}</span></li>
          ))}
        </ul>
      )}
      {selected && (
        <div className="flex flex-col gap-3 border-t border-[var(--divider)] px-3 py-3">
          {spec?.description && <p className="text-[12px] text-[var(--muted)]">{spec.description}</p>}
          {f.candidates.length > 0 && (
            <div>
              <h4 className="mb-1.5 text-[12px] font-semibold uppercase tracking-wide text-[var(--muted)]">{f.status === "ambiguous" ? "Candidates, pick the right one" : "Other candidates"}</h4>
              <ul className="m-0 flex list-none flex-col gap-1.5 p-0">
                {f.candidates.map((c, i) => (
                  <li key={i} className="flex items-center gap-2 rounded-lg border border-[var(--line)] bg-[var(--surface-1)] px-2.5 py-1.5">
                    <div className="min-w-0 flex-1">
                      <div className="break-words text-[13px]">{formatValue(c.value) || <span className="text-[var(--faint)]">No value</span>}</div>
                      {c.quote && <div className="truncate text-[12px] text-[var(--muted)]" title={c.quote}>{snippet(c.quote, 120)}</div>}
                    </div>
                    {c.confidence != null && <ConfidenceBar value={c.confidence} compact />}
                    {canCorrect && <Button size="sm" onClick={() => void onSave(name, c.value ?? null).catch(() => undefined)}>Use this value</Button>}
                  </li>
                ))}
              </ul>
            </div>
          )}
          <div>
            <h4 className="mb-1.5 text-[12px] font-semibold uppercase tracking-wide text-[var(--muted)]">Source</h4>
            <CitationList citations={f.citations} onShow={(i) => onSelect(name, null, i)} />
          </div>
          {Object.keys(f.provenance).length > 0 && (
            <details>
              <summary className="cursor-pointer text-[12px] text-[var(--muted)]">How it was found</summary>
              <JsonBlock value={f.provenance} maxHeight={200} className="mt-1.5" />
            </details>
          )}
        </div>
      )}
    </li>
  );
}

function FieldsBody() {
  const { run, fields, edits, selection, selectField, canCorrect, correctField, editRequest } = useViewer();
  const extraction = run?.extraction ?? null;
  const schemaRef = extraction?.schema_ref ?? run?.versions.schema_ref ?? null;
  const schema = useResource<ConfigVersion>(schemaRef ? `/api/docintel/schemas/${encodeURIComponent(schemaRef.id)}/versions/${encodeURIComponent(schemaRef.version)}` : null);
  const specs = useMemo(() => {
    const out: Record<string, FieldSpec> = {};
    for (const s of (schema.data?.body as ExtractionSchema | null | undefined)?.fields ?? []) out[s.name] = s;
    return out;
  }, [schema.data]);
  const [query, setQuery] = useState("");
  const [filter, setFilter] = useState<Filter>("all");
  const [editing, setEditing] = useState<string | null>(null);
  const [seenRequest, setSeenRequest] = useState(editRequest);
  const list = useRef<HTMLUListElement>(null);
  const picked = selection?.kind === "field" ? selection : null;

  // E starts editing the selected field.
  if (editRequest !== seenRequest) {
    setSeenRequest(editRequest);
    if (picked && fields[picked.name] && canCorrect) setEditing(picked.name);
  }
  useEffect(() => {
    if (picked) list.current?.querySelector(`[data-field="${CSS.escape(picked.name)}"]`)?.scrollIntoView({ block: "nearest" });
  }, [picked?.name]); // eslint-disable-line react-hooks/exhaustive-deps -- only a change of the selected field scrolls the list

  const names = Object.keys(fields);
  const needle = query.trim().toLowerCase();
  const visible = names.filter((n) => {
    const f = fields[n];
    const edited = n in edits;
    if (filter === "edited" && !edited) return false;
    if (filter === "attention" && !(f.status !== "found" || f.confidence < CONFIDENCE_HIGH || f.validation_errors.length > 0)) return false;
    return !needle || n.toLowerCase().includes(needle) || formatValue(edited ? edits[n] : fieldValue(f)).toLowerCase().includes(needle);
  });
  const found = names.filter((n) => fields[n].status === "found").length;
  const save = async (name: string, value: unknown) => {
    await correctField(name, value);
    setEditing(null);
  };

  if (!extraction) return null;
  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="flex flex-wrap items-center gap-x-4 gap-y-2 border-b border-[var(--divider)] px-3 py-2.5">
        <ConfidenceBar value={extraction.overall_confidence} label="Overall confidence" />
        <Badge>{extraction.engine}</Badge>
        {extraction.model && <Badge>{extraction.model}</Badge>}
        {extraction.needs_review && <Badge tone="warn" dot>Needs review</Badge>}
        <span className="ml-auto text-[12px] text-[var(--muted)]">{found} of {names.length} found</span>
      </div>
      <div className="flex min-h-0 flex-1 flex-col overflow-auto">
        {extraction.missing_required.length > 0 && (
          <Notice tone="warn" className="m-3 mb-0">
            <span className="font-medium">{extraction.missing_required.length} required {extraction.missing_required.length === 1 ? "field has" : "fields have"} no value: </span>
            {extraction.missing_required.map((n, i) => (
              <span key={n}>{i > 0 && ", "}<button type="button" onClick={() => selectField(n)} className="cursor-pointer text-[var(--accent-text)] underline">{n}</button></span>
            ))}
          </Notice>
        )}
        {extraction.warnings.length > 0 && (
          <Notice tone="info" className="m-3 mb-0">
            <ul className="m-0 list-disc pl-4">{extraction.warnings.map((w, i) => <li key={i}>{w}</li>)}</ul>
          </Notice>
        )}
        <div className="flex flex-wrap items-center gap-2 px-3 py-2.5">
          <SearchInput value={query} onValueChange={setQuery} placeholder="Search fields" aria-label="Search fields" wrapperClassName="min-w-0 flex-1" />
          <Segmented value={filter} onChange={setFilter} options={[{ value: "all", label: "All" }, { value: "attention", label: "Needs attention" }, { value: "edited", label: "Edited" }]} />
        </div>
        {schema.error && !schema.data && <p className="px-3 pb-2 text-[12px] text-[var(--muted)]">The schema of this run could not be read, so required markers and choices are not shown.</p>}
        {visible.length === 0 ? (
          <EmptyState compact art="search" title={names.length === 0 ? "No fields in this result" : "No field matches"} description={names.length === 0 ? "The schema of this run has no fields." : "Change the search or the filter."} />
        ) : (
          <ul ref={list} aria-label="Extracted fields" className="m-0 list-none border-t border-[var(--divider)] p-0">
            {visible.map((n) => (
              <FieldRow key={n} name={n} f={fields[n]} spec={specs[n]} edited={n in edits} editedValue={edits[n]} selected={picked?.name === n} item={picked?.name === n ? picked.item : null}
                editing={editing === n} canCorrect={canCorrect} onSelect={selectField} onEdit={setEditing} onSave={save} />
            ))}
          </ul>
        )}
        <p className="px-3 py-3 text-[12px] text-[var(--faint)]">Confidence is calibrated: {fmtPct(CONFIDENCE_HIGH)} and above is high.</p>
      </div>
    </div>
  );
}

/** The extracted values of the run: status, value, confidence with its parts, validation errors, where each value was found, candidates for ambiguous fields, and inline correction. */
export function FieldsTab() {
  const { run } = useViewer();
  return (
    <ResultGate what="extracted fields" present={!!run?.extraction} hint="This run did not extract fields: the project has no extraction schema, or extraction was skipped. Choose a schema when you re-run.">
      <FieldsBody />
    </ResultGate>
  );
}
