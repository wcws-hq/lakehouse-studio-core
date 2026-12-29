// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useMemo, useState } from "react";
import Link from "next/link";
import { Asterisk, Braces, CircleAlert, Regex, Settings2, Star } from "lucide-react";
import { Badge, Field, Input, TextArea } from "@/components/shell";
import { CheckToggle } from "@/components/ml/ui";
import type { ConfigCtx } from "../ConfigEditorFrame";
import { projectHref, useProjectCtx } from "../ProjectShell";
import { newField } from "../starters";
import type { ExtractionSchema, FieldSpec, FieldType } from "../types";
import { Card, Stat, StatRow } from "../ui";
import { FieldInspector } from "./FieldInspector";
import { FieldTree } from "./FieldTree";
import {
  duplicateOf, getField, insertField, listAt, normalizeSchema, patchField, removeField, retype, schemaIssues, schemaStats, uniqueName, type FieldPath,
} from "./fieldModel";

/** The visual editor of an extraction schema: the schema's own settings, a field tree on the left and the inspector of the selected field on the right. */
export function SchemaEditor({ ctx }: { ctx: ConfigCtx<ExtractionSchema> }) {
  const { project } = useProjectCtx();
  const { setBody, readOnly } = ctx;
  const schema = useMemo(() => normalizeSchema(ctx.body), [ctx.body]);
  const issues = useMemo(() => schemaIssues(schema), [schema]);
  const stats = useMemo(() => schemaStats(schema, issues), [schema, issues]);
  const [picked, setPicked] = useState<FieldPath | null>(null);

  // The selection falls back to the first field when it points at something that is gone.
  const selected = picked && getField(schema, picked) ? picked : schema.fields.length > 0 ? [0] : null;
  const field = selected ? getField(schema, selected) : null;
  const isDefault = project.settings.default_schema?.id === ctx.record.id;

  const update = (fn: (s: ExtractionSchema) => ExtractionSchema) => setBody((prev) => fn(normalizeSchema(prev)));
  const patchSchema = (patch: Partial<ExtractionSchema>) => update((s) => ({ ...s, ...patch }));

  const add = (parent: FieldPath) => {
    const siblings = listAt(schema, parent);
    const name = uniqueName(parent.length === 0 ? "field" : "column", siblings.map((f) => f.name));
    const created = newField(name);
    update((s) => insertField(s, parent, created));
    setPicked([...parent, siblings.length]);
  };

  const rename = (path: FieldPath, name: string) => update((s) => {
    const old = getField(s, path)?.name ?? "";
    let next = patchField(s, path, { name });
    // A column of a list is named in the list's table rules; follow the rename there.
    const parent = path.length > 1 ? getField(next, path.slice(0, -1)) : null;
    if (parent && parent.type === "array" && old && old !== name) {
      const rules = parent.rules.map((r) => {
        if (r.kind !== "table_column" || !r.columns || !(old in r.columns)) return r;
        return { ...r, columns: Object.fromEntries(Object.entries(r.columns).map(([k, v]) => [k === old ? name : k, v])) };
      });
      next = patchField(next, path.slice(0, -1), { rules });
    }
    return next;
  });

  return (
    <div className="flex flex-col gap-4">
      <StatRow>
        <Stat label="Fields" value={stats.fields} icon={<Braces />} hue="blue" />
        <Stat label="Required" value={stats.required} icon={<Asterisk />} hue="violet" />
        <Stat label="Rules" value={stats.rules} icon={<Regex />} hue="emerald" />
        <Stat label="Problems" value={stats.errors} tone="err" icon={<CircleAlert />} hue="amber" sub={stats.warnings > 0 ? `${stats.warnings} ${stats.warnings === 1 ? "warning" : "warnings"}` : undefined} />
      </StatRow>
      {isDefault && (
        <div className="flex items-center gap-2 text-[12px] text-[var(--muted)]">
          <Badge tone="ok" icon={<Star />}>Default schema</Badge>
          <span>Runs in this project use it when they name no other.</span>
          <Link href={projectHref(project.id, "settings")} className="text-[var(--accent-text)] hover:underline">Project settings</Link>
        </div>
      )}

      <Card title="Schema" icon={<Settings2 />} hue="blue" hint="Applies to the whole document.">
        <div className="grid gap-3 lg:grid-cols-2">
          <Field label="Name"><Input value={schema.name} disabled={readOnly} wrapperClassName="w-full" maxLength={80} onChange={(e) => patchSchema({ name: e.target.value })} /></Field>
          <Field label="Description"><Input value={schema.description} disabled={readOnly} wrapperClassName="w-full" maxLength={400} onChange={(e) => patchSchema({ description: e.target.value })} /></Field>
          <Field label="Instructions" hint="Guidance for the whole document, for example which currency amounts are in." className="lg:col-span-2">
            <TextArea value={schema.instructions} disabled={readOnly} rows={2} maxLength={4000} onChange={(e) => patchSchema({ instructions: e.target.value })} />
          </Field>
          <div className="flex flex-col gap-1 lg:col-span-2">
            <CheckToggle checked={schema.strict} onChange={(strict) => !readOnly && patchSchema({ strict })}>Strict: keep only the fields declared here</CheckToggle>
            <span className="text-[12px] text-[var(--muted)]">When off, extra values the model finds are kept in the result next to the declared fields.</span>
          </div>
        </div>
      </Card>

      <div className="grid items-start gap-4 xl:grid-cols-[minmax(300px,380px)_minmax(0,1fr)]">
        <Card title="Fields" hint="Select a field to edit it." className="xl:sticky xl:top-2 xl:max-h-[calc(100vh-120px)] xl:overflow-auto">
          <FieldTree schema={schema} selected={selected} onSelect={setPicked} onChange={(next) => update(() => next)} issues={issues} readOnly={readOnly} onAdd={add} />
        </Card>
        <Card title="Field">
          {field && selected ? (
            <FieldInspector key={selected.join(".")} field={field} level={selected.length - 1} isColumn={selected.length > 1 && getField(schema, selected.slice(0, -1))?.type === "array"}
              issues={issues.get(selected.join(".")) ?? []} readOnly={readOnly}
              onPatch={(patch: Partial<FieldSpec>) => update((s) => patchField(s, selected, patch))}
              onRetype={(type: FieldType) => update((s) => { const f = getField(s, selected); return f ? patchField(s, selected, retype(f, type)) : s; })}
              onRename={(name) => rename(selected, name)}
              onDuplicate={() => { const at = selected[selected.length - 1] + 1; update((s) => { const f = getField(s, selected); return f ? insertField(s, selected.slice(0, -1), duplicateOf(f, listAt(s, selected.slice(0, -1))), at) : s; }); setPicked([...selected.slice(0, -1), at]); }}
              onDelete={() => { update((s) => removeField(s, selected)); setPicked(null); }}
              onAddChild={() => add(selected)} />
          ) : (
            <p className="text-[var(--muted)]">Add a field to start. Each field is one value to extract from a document.</p>
          )}
        </Card>
      </div>
    </div>
  );
}
