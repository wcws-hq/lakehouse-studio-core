// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useSearchParams } from "next/navigation";
import { useState } from "react";
import { RefreshCw, SquareTerminal } from "lucide-react";
import { Button, EmptyState, Select } from "@/components/shell";
import { cat, enc, fmtStamp, type Overview } from "../api";
import { delta, versionQuery, type DeltaSample, type DeltaVersion } from "../delta/api";
import ResultTable from "@/components/workspace/ResultTable";
import { ErrorBox, Loading, useAsync } from "../ui";

type Sample = { columns: { name: string; type: string }[]; rows: unknown[][]; limit: number };

/** Delta tables can be read at any earlier version (time travel); the version is also settable with ?version= in the URL. */
function VersionPicker({ ov, version, onChange }: { ov: Overview; version: string; onChange: (v: string) => void }) {
  const versions = useAsync(() => delta<DeltaVersion[]>(ov, "/history"), ov.fqn);
  const list = versions.data ?? [];
  const latest = list[0]?.version;
  return (
    <Select value={version} aria-label="Table version" className="w-[320px]" onChange={onChange} options={[
      { value: "latest", label: latest === undefined ? "Latest version" : `Latest (version ${latest})` },
      ...list.slice(1).map((v) => ({ value: String(v.version), label: `Version ${v.version}, ${v.operation}${v.timestamp ? `, ${fmtStamp(v.timestamp)}` : ""}` })),
    ]} />
  );
}

export default function SampleTab({ ov }: { ov: Overview }) {
  const requested = useSearchParams().get("version");
  const [version, setVersion] = useState(requested && /^\d+$/.test(requested) ? requested : "latest");
  const base = `/table/${enc(ov.catalog)}/${enc(ov.schema)}/${enc(ov.name)}/sample?limit=100`;
  const q = useAsync(() => (ov.delta
    ? delta<DeltaSample>(ov, `/sample?limit=100${version === "latest" ? "" : `&version=${version}`}`)
    : cat<Sample>(base)), `${ov.fqn}:${version}`);
  if (q.error) return <ErrorBox message={q.error} />;
  if (!q.data) return <Loading label="Running sample query..." />;
  const { columns, rows } = q.data;
  const shown: number | null = ov.delta ? (q.data as DeltaSample).version : null;
  return (
    <div>
      <div className="mb-3 flex flex-wrap items-center gap-2">
        {ov.delta && <VersionPicker ov={ov} version={version} onChange={setVersion} />}
        <span className="text-[var(--muted)]">{rows.length === 0 ? "No rows" : `Showing the first ${rows.length} row${rows.length === 1 ? "" : "s"}`}{shown !== null && version !== "latest" ? ` of version ${shown}` : ""}</span>
        <div className="ml-auto flex items-center gap-2">
          {ov.delta && shown !== null && <Button icon={<SquareTerminal />} href={`/sql?query=${encodeURIComponent(versionQuery(ov, shown))}`}>Query this version</Button>}
          <Button icon={<RefreshCw />} loading={q.loading} onClick={q.reload}>Refresh</Button>
        </div>
      </div>
      {rows.length === 0 ? <EmptyState title="This table has no rows" /> : (
        <ResultTable columns={columns.map((c) => c.name)} types={columns.map((c) => c.type)} rows={rows} maxHeight="calc(100vh - 260px)" fileName={`${ov.name}-sample`}
          full={{ statement: `select * from "${ov.catalog}"."${ov.schema}"."${ov.name}"${ov.delta && shown !== null && version !== "latest" ? ` VERSION AS OF ${shown}` : ""}` }} />
      )}
    </div>
  );
}
