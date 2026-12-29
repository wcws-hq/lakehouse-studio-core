// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { fmtBytes, fmtStamp, type Overview } from "../api";
import { CopyName, DetailCard, TextMissing } from "../kit";
import { ErrorBox, Loading, useAsync } from "../ui";
import { delta, type DeltaDetails } from "./api";

/** Delta log facts: version, files, size, partitions, protocol and table properties. */
export default function DeltaDetailsCards({ ov }: { ov: Overview }) {
  const q = useAsync(() => delta<DeltaDetails>(ov, ""), ov.fqn);
  if (q.error) return <div className="mb-4"><ErrorBox message={q.error} /></div>;
  if (!q.data) return <Loading />;
  const d = q.data;
  const props = Object.entries(d.properties);
  const features = [...new Set([...d.protocol.reader_features, ...d.protocol.writer_features])];
  return (
    <>
      <DetailCard title="Delta table" rows={[
        ["Current version", String(d.version)],
        ["Location", <span key="loc" className="inline-flex items-center gap-1"><span className="mono break-all">{d.location}</span><CopyName text={d.location} label="Copy location" noun="Location" /></span>],
        ["Files", `${d.num_files.toLocaleString()} (average ${fmtBytes(d.avg_file_size) || "0 B"})`],
        ["Size in this version", `${fmtBytes(d.size_bytes)} (${d.size_bytes.toLocaleString()} bytes)`],
        ["Size on disk, all versions", fmtBytes(d.total_size_on_disk)],
        ["Rows", d.restricted ? <TextMissing>Hidden by a data policy</TextMissing> : d.num_records === null ? <TextMissing>Not in the file statistics</TextMissing> : d.num_records.toLocaleString()],
        ["Partition columns", d.partition_columns.length ? <span className="mono">{d.partition_columns.join(", ")}</span> : <TextMissing>Not partitioned</TextMissing>],
        ["Change data feed", d.change_data_feed ? "On" : "Off"],
        ["Created", d.created ? fmtStamp(d.created) : ""],
        ["Table ID", <span key="id" className="mono">{d.id}</span>],
      ]} />
      <DetailCard title="Protocol" rows={[
        ["Minimum reader version", String(d.protocol.min_reader_version)],
        ["Minimum writer version", String(d.protocol.min_writer_version)],
        ["Table features", features.length ? <span className="mono">{features.join(", ")}</span> : <TextMissing>None</TextMissing>],
      ]} />
      <DetailCard title="Delta properties" rows={props.length ? props.map(([k, v]) => [k, <span key={k} className="mono">{v}</span>]) : [["Properties", <TextMissing key="p">None set</TextMissing>]]} />
    </>
  );
}
