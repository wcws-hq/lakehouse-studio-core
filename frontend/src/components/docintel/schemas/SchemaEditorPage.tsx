// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { useParams } from "next/navigation";
import { FileJson, FileUp } from "lucide-react";
import { Button, toast } from "@/components/shell";
import { ConfigEditorFrame, type ConfigCtx, type FrameTab } from "../ConfigEditorFrame";
import type { ExtractionSchema } from "../types";
import { CalibrationTab } from "./CalibrationTab";
import { ExportJsonSchemaDialog } from "./ExportJsonSchemaDialog";
import { ImportJsonSchemaDialog, type ImportMode } from "./ImportJsonSchemaDialog";
import { normalizeSchema, uniqueName } from "./fieldModel";
import type { ImportResult } from "./jsonSchema";
import { SchemaEditor } from "./SchemaEditor";
import { TryItTab } from "./TryItTab";

const TABS: FrameTab<ExtractionSchema>[] = [
  { value: "try", label: "Try it", render: (ctx) => <TryItTab ctx={ctx} /> },
  { value: "calibration", label: "Calibration", render: (ctx) => <CalibrationTab ctx={ctx} /> },
];

/** Import and export buttons of the header, with their dialogs. */
function SchemaActions({ ctx }: { ctx: ConfigCtx<ExtractionSchema> }) {
  const [dialog, setDialog] = useState<null | "import" | "export">(null);

  const apply = (result: ImportResult, mode: ImportMode) => {
    ctx.setBody((prev) => {
      const cur = normalizeSchema(prev);
      if (mode === "replace") return { ...cur, description: cur.description || result.schema.description, fields: result.schema.fields };
      const taken = cur.fields.map((f) => f.name);
      const added = result.schema.fields.map((f) => { const name = uniqueName(f.name, taken); taken.push(name); return { ...f, name }; });
      return { ...cur, fields: [...cur.fields, ...added] };
    });
    setDialog(null);
    toast.success(`${mode === "replace" ? "Replaced the fields with" : "Added"} ${result.schema.fields.length} imported ${result.schema.fields.length === 1 ? "field" : "fields"}. Save a version to keep them.`);
  };

  return (
    <>
      <Button icon={<FileUp />} disabled={ctx.readOnly} onClick={() => setDialog("import")}>Import</Button>
      <Button icon={<FileJson />} onClick={() => setDialog("export")}>Export</Button>
      {dialog === "import" && <ImportJsonSchemaDialog existing={ctx.body.fields.length > 0} confirmLabel="Apply to the editor" onClose={() => setDialog(null)} onImport={apply} />}
      {dialog === "export" && <ExportJsonSchemaDialog schemaId={ctx.record.id} version={ctx.version} name={ctx.record.name} unsaved={ctx.dirty} onClose={() => setDialog(null)} />}
    </>
  );
}

/** `/docintel/<project>/schemas/<id>`: the visual schema editor in the shared configuration frame, with Try it and Calibration tabs and JSON Schema import and export. */
export function SchemaEditorPage() {
  const { id } = useParams<{ id: string }>();
  return <ConfigEditorFrame<ExtractionSchema> kind="schema" id={decodeURIComponent(id)} editor={(ctx) => <SchemaEditor ctx={ctx} />} tabs={TABS} actions={(ctx) => <SchemaActions ctx={ctx} />} />;
}
