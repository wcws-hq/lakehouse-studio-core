// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useParams } from "next/navigation";
import { ConfigEditorFrame } from "../ConfigEditorFrame";
import type { Taxonomy } from "../types";
import { CsvImportButton } from "./CsvImport";
import { ModelTab } from "./ModelTab";
import { TaxonomyEditor } from "./TaxonomyEditor";
import { TryIt } from "./TryIt";

/** `/docintel/<project>/taxonomies/<id>`: the label tree and settings editor, with the trained Model and Try it tabs (`?tab=model`, `?tab=try`). */
export function TaxonomyEditorPage() {
  const { id } = useParams<{ id: string }>();
  return (
    <ConfigEditorFrame<Taxonomy> kind="taxonomy" id={id}
      editor={(ctx) => <TaxonomyEditor ctx={ctx} />}
      actions={(ctx) => <CsvImportButton ctx={ctx} />}
      tabs={[
        { value: "model", label: "Model", render: (ctx) => <ModelTab ctx={ctx} /> },
        { value: "try", label: "Try it", render: (ctx) => <TryIt ctx={ctx} /> },
      ]} />
  );
}
