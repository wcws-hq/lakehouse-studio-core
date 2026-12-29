// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { cat, enc, fmtBytes, fmtStamp, type Overview } from "../api";
import { CopyName, DetailCard, PanelCard, TextMissing } from "../kit";
import DeltaDetailsCards from "../delta/DeltaDetails";
import { ErrorBox, Loading, useAsync } from "../ui";

type Details = {
  id: string; row_count: number; column_count: number; size_bytes: number | null; created: string | null; modified: string | null;
  table_type: string; data_source: string; owner: string; storage: string | null; ddl: string; ddl_source: "engine" | "reconstructed" | "hidden";
  properties: { key: string; value: string }[];
};

export default function DetailsTab({ ov }: { ov: Overview }) {
  const q = useAsync(() => cat<Details>(`/table/${enc(ov.catalog)}/${enc(ov.schema)}/${enc(ov.name)}/details`), ov.fqn);
  if (q.error) return <ErrorBox message={q.error} />;
  if (!q.data) return <Loading />;
  const d = q.data;
  const none = <TextMissing>Not tracked yet</TextMissing>;
  return (
    <div>
      <DetailCard title={`About this ${ov.kind === "VIEW" ? "view" : "table"}`} rows={[
        ["Created at", d.created ? fmtStamp(d.created) : none],
        ["Created by", d.owner],
        ["Table ID", d.id],
        ["Type", d.table_type],
        ["Rows", d.row_count.toLocaleString()],
        ["Columns", String(d.column_count)],
        ["Size", d.size_bytes === null ? <TextMissing>Not reported by {d.data_source}</TextMissing> : `${fmtBytes(d.size_bytes)} (${d.size_bytes.toLocaleString()} bytes)`],
        ["Updated at", d.modified ? fmtStamp(d.modified) : none],
        ["Storage location", d.storage ? <span className="mono break-all">{d.storage}</span> : <TextMissing>Managed by {d.data_source}</TextMissing>],
        ["Data source", d.data_source],
        ["Full name", <span key="n" className="inline-flex items-center gap-1"><span className="mono">{ov.fqn}</span><CopyName text={ov.fqn} /></span>],
      ]} />

      {ov.delta && <DeltaDetailsCards ov={ov} />}

      {d.properties.length > 0 && (
        <DetailCard title="Properties" rows={d.properties.map((p) => [p.key, <span key={p.key} className="mono">{p.value}</span>])} />
      )}

      <PanelCard title={ov.kind === "VIEW" ? "View definition" : "Table definition"} actions={<CopyName text={d.ddl} label="Copy DDL" noun="DDL" />}>
        <pre className="mono overflow-auto p-3 text-[12px] leading-5">{d.ddl}</pre>
        {d.ddl_source === "reconstructed" && <div className="px-3 pb-3 text-[var(--muted)]">The engine does not expose the original statement, so this was reconstructed from the column list.</div>}
      </PanelCard>
    </div>
  );
}
