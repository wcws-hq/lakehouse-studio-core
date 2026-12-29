// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import dynamic from "next/dynamic";
import type { CatalogContext } from "@/components/sql/completion";
import { formatSql } from "@/components/sql/formatSql";

const MonacoEditor = dynamic(() => import("@/components/sql/MonacoEditor"), {
  ssr: false,
  loading: () => <div className="grid h-full place-items-center text-[var(--muted)]">Loading editor</div>,
});

/** Monaco SQL editor bound to one dataset. Cmd/Ctrl+Enter runs the dataset, Cmd/Ctrl+Shift+F formats it, Cmd/Ctrl+I opens Generate. */
export default function DatasetSql({ id, value, onChange, onRun, onGenerate, catalog }: { id: string; value: string; onChange: (v: string) => void; onRun: () => void; onGenerate: () => void; catalog: CatalogContext }) {
  return (
    <MonacoEditor path={`dashboard-dataset-${id}`} value={value} onChange={onChange} onRun={onRun} onSave={() => undefined}
      onGenerate={onGenerate} onFormat={() => onChange(formatSql(value).trim())} onSelectionChange={() => undefined} onMount={() => undefined} catalog={catalog} />
  );
}
