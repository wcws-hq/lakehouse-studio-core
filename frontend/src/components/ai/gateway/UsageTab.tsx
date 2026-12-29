// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { useMemo, useState } from "react";
import { Activity, Boxes, Coins, Timer, Wallet } from "lucide-react";
import { Badge, Select, Skeleton, Table } from "@/components/shell";
import { EmptyState, ErrorBox, useFetch } from "@/components/ml/ui";
import type { CartesianSpec } from "@/components/charts";
import type { Usage } from "../types";
import RequestLogs from "./RequestLogs";
import { ChartCard } from "./charts";
import { Stat, compact, fmtMs, gatewayHref, usd } from "./ui";

function days(since: string): string[] {
  const out: string[] = [];
  for (const d = new Date(`${since}T00:00:00Z`); d <= new Date(); d.setUTCDate(d.getUTCDate() + 1)) out.push(d.toISOString().slice(0, 10));
  return out;
}

type Breakdown = { id: string; kind: "source" | "key"; name: string; requests: number; tokens: number; cost: number };

export default function UsageTab() {
  const [range, setRange] = useState("14");
  const { data, error } = useFetch<Usage>(`/api/gateway/usage?days=${range}`, 10000);

  const specs = useMemo(() => {
    if (!data) return null;
    const labels = days(data.since);
    const models = [...new Set(data.by_day.map((d) => d.model))];
    const cell = new Map(data.by_day.map((e) => [`${e.day}|${e.model}`, e]));
    const base = { type: "cartesian" as const, categories: labels.map((d) => d.slice(5)), stack: "stacked" as const, legend: "bottom" as const };
    const per = (pick: (e: Usage["by_day"][number]) => number) => models.map((m) => ({ name: m, values: labels.map((d) => { const e = cell.get(`${d}|${m}`); return e ? pick(e) : 0; }) }));
    const requests: CartesianSpec = { ...base, series: per((e) => e.requests).map((s) => ({ ...s, kind: "bar" as const })) };
    const tokens: CartesianSpec = { ...base, smooth: true, y: { format: compact }, series: per((e) => e.tokens).map((s) => ({ ...s, kind: "area" as const, format: compact })) };
    const spend: CartesianSpec = { ...base, y: { format: (v) => `$${v}` }, series: per((e) => e.cost).map((s) => ({ ...s, kind: "bar" as const, format: usd })) };
    return { requests, tokens, spend };
  }, [data]);

  const breakdown: Breakdown[] = useMemo(() => [
    ...(data?.by_source ?? []).map((s): Breakdown => ({ id: `s:${s.source}`, kind: "source", name: s.source, requests: s.requests, tokens: s.tokens ?? 0, cost: s.cost ?? 0 })),
    ...(data?.by_key ?? []).map((k): Breakdown => ({ id: `k:${k.key_name}`, kind: "key", name: k.key_name, requests: k.requests, tokens: k.tokens ?? 0, cost: k.cost ?? 0 })),
  ], [data]);

  const t = data?.totals;
  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center gap-2">
        <span className="text-[var(--muted)]">Recorded by the gateway for every request, including failures.</span>
        <Select aria-label="Time range" className="ml-auto" value={range} onChange={setRange} options={[{ value: "7", label: "Last 7 days" }, { value: "14", label: "Last 14 days" }, { value: "30", label: "Last 30 days" }, { value: "90", label: "Last 90 days" }]} />
      </div>
      {error && <ErrorBox>{error}</ErrorBox>}
      {data && t && (
        <>
          <div className="grid grid-cols-2 gap-3 lg:grid-cols-5">
            <Stat icon={<Activity />} hue="blue" label="Requests" value={t.requests.toLocaleString()} sub={t.errors ? `${t.errors} failed` : "None failed"} />
            <Stat icon={<Coins />} hue="violet" label="Total tokens" value={compact(t.total_tokens)} sub={`${compact(t.prompt_tokens)} in, ${compact(t.completion_tokens)} out`} />
            <Stat icon={<Wallet />} hue="emerald" label="Spend" value={usd(t.cost)} sub="Local models cost $0" />
            <Stat icon={<Timer />} hue="amber" label="Avg latency" value={t.avg_latency_ms == null ? "-" : fmtMs(Math.round(t.avg_latency_ms))} />
            <Stat icon={<Boxes />} hue="cyan" label="Models used" value={String(data.by_model.length)} />
          </div>
          {t.requests === 0 ? (
            <EmptyState art="chart" title="No requests in this period" description="Send a message in the Playground or call an endpoint and usage shows up here." />
          ) : (
            <>
              <div className="grid gap-4 lg:grid-cols-2">
                <ChartCard title="Requests per day" spec={specs?.requests ?? null} icon={<Activity />} hue="blue" />
                <ChartCard title="Tokens per day" spec={specs?.tokens ?? null} icon={<Coins />} hue="violet" />
                <ChartCard title="Spend per day (USD)" spec={specs?.spend ?? null} icon={<Wallet />} hue="emerald" />
                <section className="min-w-0">
                  <h3 className="mb-2 text-[14px] font-semibold">By source and key</h3>
                  <Table
                    rows={breakdown} rowKey={(b) => b.id} density="dense"
                    columns={[
                      { key: "name", header: "Name", cell: (b) => <span className="flex min-w-0 items-center gap-2"><span className="truncate">{b.name}</span><Badge tone={b.kind === "key" ? "info" : "neutral"}>{b.kind}</Badge></span> },
                      { key: "req", header: "Requests", width: "22%", align: "right", cell: (b) => b.requests.toLocaleString() },
                      { key: "tok", header: "Tokens", width: "20%", align: "right", cell: (b) => compact(b.tokens) },
                      { key: "spend", header: "Spend", width: "18%", align: "right", cell: (b) => usd(b.cost) },
                    ]}
                    empty={<EmptyState art="list" compact title="No sources yet" />}
                  />
                </section>
              </div>

              <section>
                <h3 className="mb-2 text-[14px] font-semibold">By model</h3>
                <Table
                  rows={data.by_model} rowKey={(m) => m.model}
                  columns={[
                    { key: "model", header: "Model", cell: (m) => <Link href={gatewayHref(m.model, "metrics")} className="font-medium text-[var(--link)] hover:underline">{m.model}</Link> },
                    { key: "req", header: "Requests", align: "right", cell: (m) => m.requests.toLocaleString() },
                    { key: "pt", header: "Prompt tokens", align: "right", cell: (m) => m.prompt_tokens.toLocaleString() },
                    { key: "ct", header: "Completion tokens", align: "right", cell: (m) => m.completion_tokens.toLocaleString() },
                    { key: "spend", header: "Spend", align: "right", cell: (m) => usd(m.cost) },
                    { key: "lat", header: "Avg latency", align: "right", cell: (m) => (m.avg_latency_ms == null ? "-" : fmtMs(Math.round(m.avg_latency_ms))) },
                    { key: "err", header: "Errors", align: "right", cell: (m) => <span className={m.errors ? "text-[var(--err)]" : ""}>{m.errors}</span> },
                  ]}
                />
              </section>
            </>
          )}
        </>
      )}
      {!data && !error && (
        <div className="grid grid-cols-2 gap-3 lg:grid-cols-5" aria-busy>
          {Array.from({ length: 5 }, (_, i) => <Skeleton key={i} className="h-[74px] rounded-xl" />)}
        </div>
      )}
      <RequestLogs />
    </div>
  );
}
