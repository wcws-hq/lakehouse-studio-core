// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useMemo } from "react";
import { TrendChart, useFetch, type TrendSeries } from "../shared";

type Trends = { series: { suite_id: string; name: string; table: string; points: { at: number; pass_rate: number | null; status: string }[] }[] };

/** Pass rate of a suite over time (share of checks that passed in each run). Remount with a new `key` to refetch after a run. */
export function SuiteTrend({ suiteId, days = 30, height = 160 }: { suiteId: string; days?: number; height?: number }) {
  const res = useFetch<Trends>(`/api/quality/trends?suite=${suiteId}&days=${days}`);
  const series = useMemo<TrendSeries[]>(
    () => (res.data?.series ?? []).map((s) => ({ name: "Pass rate", tone: "ok", points: s.points.map((p) => [p.at, p.pass_rate] as [number, number | null]) })),
    [res.data],
  );
  return <TrendChart series={series} percent height={height} ariaLabel={`Pass rate of the last ${days} days`} empty={res.error ?? (res.data ? "Run the suite to start a trend" : "Loading the trend")} />;
}
