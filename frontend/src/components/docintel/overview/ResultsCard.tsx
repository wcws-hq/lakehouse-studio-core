// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { Download, Table2 } from "lucide-react";
import { API } from "@/app/lib";
import { DataGrid } from "@/components/grid";
import { Button, EmptyState } from "@/components/shell";
import { useFetch } from "../api";
import { Card, LoadError } from "../ui";
import type { ProjectRecord } from "../types";

type Results = { columns: string[]; rows: unknown[][]; table?: string | null; total?: number };

/** The newest rows of the project's results table, read through the governed engine as the signed-in person, with a link to the table in the Catalog. */
export function ResultsCard({ project }: { project: ProjectRecord }) {
  const res = useFetch<Results>(project.settings.write_results ? `/api/docintel/projects/${encodeURIComponent(project.id)}/results?limit=25` : null);
  const table = res.data?.table;
  return (
    <Card title="Results table" hint="One row per processed document. Query it in SQL or build a dashboard on it." icon={<Table2 />} hue="violet"
      actions={<>
        {table && <Link href={`/catalog?obj=${table.split(".").join("/")}`} className="text-[13px] text-[var(--accent-text)] hover:underline">Open in Catalog</Link>}
        <Button size="sm" icon={<Download />} href={`${API}/api/docintel/projects/${encodeURIComponent(project.id)}/results?format=csv&limit=100000`} download>CSV</Button>
      </>}>
      {!project.settings.write_results ? <EmptyState compact art="data" title="Results are not written to a table" description="Turn on Write results to a table in the project Settings." />
        : res.error ? <LoadError compact title="The results table could not be read" message={res.error} onRetry={res.reload} />
        : !res.data ? <div className="h-[120px]" role="status" aria-label="Loading results" />
        : res.data.rows.length === 0 ? <EmptyState compact art="data" title="No rows yet" description="Rows appear here as documents are processed." />
        : <div className="h-[320px]"><DataGrid columns={res.data.columns.map((name) => ({ name }))} rows={res.data.rows} download={{ fileName: `${project.name} results` }} /></div>}
    </Card>
  );
}
