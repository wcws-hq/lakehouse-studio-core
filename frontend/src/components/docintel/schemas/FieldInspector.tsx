// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { CopyPlus, ListTree, Trash2 } from "lucide-react";
import { Button, Field, Input, Select, TextArea } from "@/components/shell";
import { CheckToggle, Segmented } from "@/components/ml/ui";
import { newField } from "../starters";
import { FIELD_TYPES, type FieldSpec, type FieldType } from "../types";
import { Notice } from "../ui";
import { Block, ChipsInput, NumberInput, Section } from "./controls";
import { MAX_DEPTH, SCALAR_TYPES, parseExample, type Issue } from "./fieldModel";
import { RegexTester } from "./RegexTester";
import { RulesEditor } from "./RulesEditor";
import { TYPE_META } from "./typeMeta";

const ENGINES = [
  { value: "auto", label: "Follow the run" },
  { value: "rules", label: "Rules only" },
  { value: "llm", label: "Model only" },
  { value: "hybrid", label: "Rules first, model for the rest" },
] as const;

const DATE_ORDERS = [
  { value: "auto", label: "Detect from the document" },
  { value: "DMY", label: "Day first (31/12/2026)" },
  { value: "MDY", label: "Month first (12/31/2026)" },
  { value: "YMD", label: "Year first (2026-12-31)" },
] as const;

const typeLabel = (t: FieldType) => <span className="flex items-center gap-2 [&_svg]:size-4 [&_svg]:text-[var(--muted)]">{TYPE_META[t].icon}{TYPE_META[t].label}</span>;

/** Every property of one field, in sections: identity, constraints for its type, the engine, and its deterministic rules. */
export function FieldInspector({ field, level, isColumn, issues, readOnly, onPatch, onRetype, onRename, onDuplicate, onDelete, onAddChild }: {
  field: FieldSpec;
  level: number;
  /** The field is a column of an array of rows: rules and engine belong to the array. */
  isColumn: boolean;
  issues: Issue[];
  readOnly: boolean;
  onPatch: (patch: Partial<FieldSpec>) => void;
  onRetype: (type: FieldType) => void;
  onRename: (name: string) => void;
  onDuplicate: () => void;
  onDelete: () => void;
  onAddChild: () => void;
}) {
  const nameIssue = issues.find((i) => i.level === "err" && /name|unique|letters/i.test(i.message));
  const enumIssue = issues.find((i) => i.level === "err" && /enum/i.test(i.message));
  const others = issues.filter((i) => i !== nameIssue && i !== enumIssue);
  const container = field.type === "object" || (field.type === "array" && field.item_type === null);
  const canNest = container && level < MAX_DEPTH;
  const typeOptions = FIELD_TYPES.map((t) => ({ value: t, label: typeLabel(t), disabled: level >= MAX_DEPTH && t === "object" }));

  return (
    <div className="flex flex-col gap-5">
      <div className="flex flex-wrap items-center gap-2">
        <h2 className="min-w-0 flex-1 truncate text-[14px] font-semibold">{field.name || "Unnamed field"}</h2>
        {canNest && <Button icon={<ListTree />} disabled={readOnly} onClick={onAddChild}>Add {field.type === "object" ? "property" : "column"}</Button>}
        <Button icon={<CopyPlus />} disabled={readOnly} onClick={onDuplicate}>Duplicate</Button>
        <Button variant="danger" icon={<Trash2 />} disabled={readOnly} onClick={onDelete}>Delete</Button>
      </div>

      {others.length > 0 && (
        <div className="flex flex-col gap-1.5">
          {others.map((i, k) => <Notice key={k} tone={i.level === "err" ? "err" : "warn"}>{i.message}</Notice>)}
        </div>
      )}

      <Section title="Field">
        <div className="grid gap-3 sm:grid-cols-2">
          <Field label="Name" required error={nameIssue?.message} hint="The key of this field in results and in SQL.">
            <Input value={field.name} disabled={readOnly} invalid={!!nameIssue} wrapperClassName="w-full" className="font-mono" spellCheck={false} maxLength={64} onChange={(e) => onRename(e.target.value)} />
          </Field>
          <Field label="Type">
            <Select value={field.type} disabled={readOnly} aria-label="Type" className="w-full" options={typeOptions} onChange={onRetype} />
          </Field>
        </div>
        <CheckToggle checked={field.required} onChange={(required) => !readOnly && onPatch({ required })}>Required: a result without it needs review</CheckToggle>
        <Field label="Description" hint="Says what to find and where it usually is. The model reads it.">
          <TextArea value={field.description} disabled={readOnly} rows={2} maxLength={1000} onChange={(e) => onPatch({ description: e.target.value })} />
        </Field>
        <Field label="Instructions" hint="Extra guidance for the model, added to the description.">
          <TextArea value={field.instructions} disabled={readOnly} rows={2} maxLength={2000} onChange={(e) => onPatch({ instructions: e.target.value })} />
        </Field>
        <Block label="Aliases" hint="Other names the document uses for it: labels, synonyms, other languages.">
          <ChipsInput label="aliases" values={field.aliases} disabled={readOnly} onChange={(aliases) => onPatch({ aliases })} placeholder="Invoice No, Inv #" />
        </Block>
        <Block label="Examples" hint="Typical values. They steer the model and are shown in the evaluation views.">
          <ChipsInput label="examples" values={field.examples.map((e) => (typeof e === "string" ? e : JSON.stringify(e)))} disabled={readOnly}
            onChange={(list) => onPatch({ examples: list.map((t) => parseExample(field.type, t)) })} />
        </Block>
      </Section>

      {(field.type === "enum" || field.type === "string") && (
        <Section title={field.type === "enum" ? "Allowed values" : "Value constraints"}>
          <Block label={field.type === "enum" ? "Values" : "Restrict to these values (optional)"} hint={enumIssue?.message ?? (field.type === "enum" ? "The result is always one of these." : "Leave empty to allow any text.")}>
            <ChipsInput label="allowed values" values={field.enum ?? []} disabled={readOnly} onChange={(values) => onPatch({ enum: values.length === 0 && field.type === "string" ? null : values })} placeholder="Type a value and press Enter, or paste a comma separated list" />
          </Block>
          {field.type === "string" && (
            <>
              <Field label="Pattern" hint="The value must match this regular expression (Python syntax).">
                <Input value={field.pattern ?? ""} disabled={readOnly} wrapperClassName="w-full" className="font-mono" spellCheck={false} placeholder="^[A-Z]{3}-\d+$"
                  onChange={(e) => onPatch({ pattern: e.target.value === "" ? null : e.target.value })} />
              </Field>
              {field.pattern && <RegexTester label="Field pattern" pattern={field.pattern} perLine />}
              <div className="grid gap-3 sm:grid-cols-2">
                <Field label="Minimum length"><NumberInput label="Minimum length" min={0} step={1} value={field.min_length} disabled={readOnly} onChange={(v) => onPatch({ min_length: v === null ? null : Math.max(0, Math.round(v)) })} /></Field>
                <Field label="Maximum length"><NumberInput label="Maximum length" min={0} step={1} value={field.max_length} disabled={readOnly} onChange={(v) => onPatch({ max_length: v === null ? null : Math.max(0, Math.round(v)) })} /></Field>
              </div>
            </>
          )}
        </Section>
      )}

      {(field.type === "number" || field.type === "integer" || field.type === "currency") && (
        <Section title="Value constraints">
          <div className="grid gap-3 sm:grid-cols-2">
            <Field label="Minimum"><NumberInput label="Minimum" value={field.minimum} disabled={readOnly} onChange={(minimum) => onPatch({ minimum })} /></Field>
            <Field label="Maximum"><NumberInput label="Maximum" value={field.maximum} disabled={readOnly} onChange={(maximum) => onPatch({ maximum })} /></Field>
          </div>
          {field.type === "currency" && (
            <Field label="Default currency" hint="An ISO 4217 code, used when the document shows only a symbol or nothing.">
              <Input value={field.currency ?? ""} disabled={readOnly} wrapperClassName="w-40" className="font-mono uppercase" maxLength={3} placeholder="USD" spellCheck={false}
                onChange={(e) => onPatch({ currency: e.target.value === "" ? null : e.target.value.toUpperCase() })} />
            </Field>
          )}
        </Section>
      )}

      {field.type === "date" && (
        <Section title="Date">
          <Field label="Order of ambiguous dates" hint="How to read 04/05/2026.">
            <Select value={field.date_order} disabled={readOnly} aria-label="Order of ambiguous dates" className="w-full sm:w-72" options={[...DATE_ORDERS]} onChange={(date_order) => onPatch({ date_order })} />
          </Field>
        </Section>
      )}

      {field.type === "array" && (
        <Section title="List items" hint="A list holds simple values, or rows with named columns such as the lines of an invoice.">
          <Segmented value={field.item_type === null ? "rows" : "values"} onChange={(kind) => {
            if (readOnly || (kind === "rows" && level >= MAX_DEPTH)) return;
            if (kind === "rows") onPatch({ item_type: null, fields: field.fields.length > 0 ? field.fields : [newField("column_1")] });
            else onPatch({ item_type: "string", fields: [], rules: field.rules.filter((r) => r.kind !== "table_column") });
          }} options={[{ value: "values", label: "Simple values" }, { value: "rows", label: "Rows with columns" }]} />
          {field.item_type !== null
            ? (
              <Field label="Type of each value">
                <Select value={field.item_type} disabled={readOnly} aria-label="Type of each value" className="w-full sm:w-72" options={SCALAR_TYPES.map((t) => ({ value: t, label: typeLabel(t) }))} onChange={(item_type) => onPatch({ item_type })} />
              </Field>
            )
            : <p className="text-[12px] text-[var(--muted)]">Columns are the fields nested under this list in the tree. {canNest ? "Use Add column to create one." : ""}</p>}
        </Section>
      )}

      {field.type === "object" && <p className="text-[12px] text-[var(--muted)]">The properties of this group are the fields nested under it in the tree. Use Add property to create one.</p>}

      {!isColumn && field.type !== "object" && (
        <Section title="Engine" hint="Overrides the engine chosen for the run, for this field only.">
          <Select value={field.engine} disabled={readOnly} aria-label="Engine for this field" className="w-full sm:w-72" options={[...ENGINES]} onChange={(engine) => onPatch({ engine })} />
        </Section>
      )}

      <Section title="Rules" hint="Deterministic extractors that run without a model. The first rule that finds a value wins.">
        {isColumn
          ? <p className="text-[12px] text-[var(--muted)]">Columns are filled by the table rule of the list they belong to. Edit that list to map table headers to this column.</p>
          : <RulesEditor field={field} disabled={readOnly} onChange={(rules) => onPatch({ rules })} />}
      </Section>
    </div>
  );
}
