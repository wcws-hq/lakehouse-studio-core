// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEngine, type Overview } from "../api";
import { ErrorBox, Loading, useAsync } from "../ui";
import ColumnMasks from "./ColumnMasks";
import PostgresPanel from "./PostgresPanel";
import PreviewPanel from "./PreviewPanel";
import RowFilters from "./RowFilters";
import Tags from "./Tags";
import { pol, type TablePolicies } from "./api";

/** Data governance for one table: row filters, column masks, tags, a preview-as simulator, and PostgreSQL enforcement scripts. */
export default function PoliciesTab({ ov }: { ov: Overview }) {
  const engine = useEngine();
  const q = useAsync(() => pol<TablePolicies>(`/data/table?fqn=${encodeURIComponent(ov.fqn)}`), `${ov.fqn}:${engine ?? ""}`);
  if (q.error) return <ErrorBox message={q.error} />;
  if (!q.data) return <Loading label="Loading policies..." />;
  const data = q.data;
  const version = `${data.row_filters.length}.${data.column_masks.length}.${data.tag_masks.length}.${data.row_filters.map((f) => f.updated_at).join()}`;
  return (
    <div className="flex flex-col">
      <p className="mb-4 max-w-[820px] text-[var(--muted)]">
        Policies are enforced on every query that reads this table: the SQL editor, notebooks, dashboards, Vyx, apps and jobs. Administrators are exempt unless a policy says otherwise.
      </p>
      <RowFilters fqn={ov.fqn} data={data} reload={q.reload} />
      <ColumnMasks fqn={ov.fqn} data={data} reload={q.reload} />
      <Tags fqn={ov.fqn} data={data} reload={q.reload} />
      <PreviewPanel fqn={ov.fqn} data={data} />
      {engine?.startsWith("postgres") && <PostgresPanel fqn={ov.fqn} version={version} />}
    </div>
  );
}
