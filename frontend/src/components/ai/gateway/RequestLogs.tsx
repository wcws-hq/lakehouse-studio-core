// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { ScrollText } from "lucide-react";
import { Badge, IconTile, Select, Table } from "@/components/shell";
import { EmptyState, Pager, useFetch } from "@/components/ml/ui";
import type { LogPage } from "../types";
import { fmtDate, fmtMs } from "./ui";

const PAGE = 20;
const ANY = "__any__";

/** Every request the gateway handled, newest first, filterable. With `model` set it shows that endpoint only. */
export default function RequestLogs({ model }: { model?: string }) {
  const [status, setStatus] = useState(ANY);
  const [key, setKey] = useState(ANY);
  const [source, setSource] = useState(ANY);
  const [hours, setHours] = useState("0");
  const [page, setPage] = useState(0);
  const qs = new URLSearchParams({ limit: String(PAGE), offset: String(page * PAGE) });
  if (model) qs.set("model", model);
  if (status !== ANY) qs.set("status", status);
  if (key !== ANY) qs.set("key", key);
  if (source !== ANY) qs.set("source", source);
  if (hours !== "0") qs.set("hours", hours);
  const { data, error } = useFetch<LogPage>(`/api/gateway/logs?${qs}`, 10000);

  const set = (fn: (v: string) => void) => (v: string) => { fn(v); setPage(0); };
  const opts = (label: string, values: string[]) => [{ value: ANY, label }, ...values.map((v) => ({ value: v, label: v }))];
  const filtered = status !== ANY || key !== ANY || source !== ANY || hours !== "0";

  return (
    <div>
      <div className="mb-3 flex flex-wrap items-center gap-2">
        <span className="mr-2 flex items-center gap-2"><IconTile icon={<ScrollText />} hue="cyan" size="sm" /><h3 className="text-[14px] font-semibold">Request logs</h3></span>
        <Select aria-label="Status" value={status} onChange={set(setStatus)} options={[{ value: ANY, label: "Any status" }, { value: "success", label: "Succeeded" }, { value: "failure", label: "Failed" }]} />
        <Select aria-label="Key" value={key} onChange={set(setKey)} options={opts("Any key", data?.filters.keys ?? [])} />
        <Select aria-label="Source" value={source} onChange={set(setSource)} options={opts("Any source", data?.filters.sources ?? [])} />
        <Select aria-label="Time" value={hours} onChange={set(setHours)} options={[{ value: "0", label: "All time" }, { value: "1", label: "Last hour" }, { value: "24", label: "Last 24 hours" }, { value: "168", label: "Last 7 days" }]} />
        {data && <span className="ml-auto text-[var(--muted)]">{data.total.toLocaleString()} request{data.total === 1 ? "" : "s"}</span>}
      </div>
      <Table
        rows={data?.items ?? []} rowKey={(l) => String(l.id)} loading={!data && !error} error={error}
        columns={[
          { key: "ts", header: "Time", width: "15%", cell: (l) => fmtDate(l.ts) },
          ...(model ? [] : [{ key: "model", header: "Endpoint", width: "15%", cell: (l: LogPage["items"][number]) => l.model }]),
          { key: "key", header: "Key", width: "13%", cell: (l) => l.key_name },
          { key: "src", header: "Source", width: "11%", cell: (l) => l.source ?? "api" },
          { key: "tok", header: "Tokens in / out", width: "12%", align: "right", cell: (l) => `${l.prompt_tokens} / ${l.completion_tokens}` },
          { key: "lat", header: "Latency", width: "9%", align: "right", cell: (l) => fmtMs(l.latency_ms) },
          { key: "status", header: "Status", cell: (l) => (l.status === "success" ? <Badge tone="ok" dot>Success</Badge> : <span title={l.error ?? ""} className="flex min-w-0 items-center gap-2"><Badge tone="err" dot>Failed</Badge><span className="truncate text-[12px] text-[var(--muted)]">{l.error}</span></span>) },
        ]}
        empty={<EmptyState art="list" compact title={filtered ? "No requests match" : "No requests yet"}
          description={filtered ? "Change the filters." : model ? `Requests to ${model} appear here as soon as something calls it.` : "Requests appear here as soon as something calls an endpoint."} />}
      />
      {data && data.total > PAGE && <Pager page={page} hasNext={(page + 1) * PAGE < data.total} onPage={setPage} />}
    </div>
  );
}
