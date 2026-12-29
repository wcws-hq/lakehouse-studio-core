// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useMemo } from "react";
import { TrendChart, useFetch, type TrendSeries } from "../shared";

type Trends = { series: { suite_id: string; name: string; points: { at: number; pass_rate: number | null }[] }[] };

/** Pass rate over time of every suite on one table. */
export function TableTrends({ table, days = 30, height = 200 }: { table: string; days?: number; height?: number }) {
  const res = useFetch<Trends>(`/api/quality/trends?table=${encodeURIComponent(table)}&days=${days}`);
  const series = useMemo<TrendSeries[]>(
    () => (res.data?.series ?? []).map((s) => ({ name: s.name, points: s.points.map((p) => [p.at, p.pass_rate] as [number, number | null]) })),
    [res.data],
  );
  return <TrendChart series={series} percent height={height} ariaLabel={`Pass rate of ${table}`} empty={res.error ?? "No runs in this period"} />;
}
