// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useMemo, type ReactNode } from "react";
import { Activity, Coins, Cpu } from "lucide-react";
import { VizChart, type CartesianSpec } from "@/components/charts";
import { IconTile, type Hue } from "@/components/shell";
import { fmtCost, fmtHours, PROVIDER_LABELS, type CloudRow, type UsageDay, type UsageItem } from "./UsageModel";

function Card({ title, note, icon, hue, children }: { title: string; note?: string; icon: ReactNode; hue: Hue; children: ReactNode }) {
  return (
    <section aria-label={title} className="min-w-0 rounded-lg border border-[var(--line)] bg-[var(--panel)] p-4">
      <div className="flex items-center gap-3">
        <IconTile icon={icon} hue={hue} />
        <div className="min-w-0">
          <h3 className="text-[14px] font-semibold leading-5">{title}</h3>
          {note && <p className="text-[12px] leading-4 text-[var(--muted)]">{note}</p>}
        </div>
      </div>
      <div className="mt-3 h-[240px]">{children}</div>
    </section>
  );
}

const shortDate = (d: string) => d.slice(5);

/** The three charts of the usage page: queries per day by workspace, compute hours by workspace, pool cost by provider. Colors come from the --chart-* tokens. */
export default function UsageCharts({ items, daily, cloud }: { items: UsageItem[]; daily: UsageDay[]; cloud: CloudRow[] }) {
  const queries = useMemo<CartesianSpec | null>(() => {
    const dates = [...new Set(daily.map((d) => d.date))].sort();
    if (dates.length === 0 || daily.every((d) => d.queries === null)) return null;
    return {
      type: "cartesian", stack: "stacked", legend: "bottom", categories: dates.map(shortDate),
      y: { title: "Queries", min: 0 },
      series: items.map((it) => ({
        name: it.name, kind: "bar" as const,
        values: dates.map((date) => daily.find((d) => d.slug === it.slug && d.date === date)?.queries ?? null),
        format: (v: number) => `${v.toLocaleString()} queries`,
      })),
    };
  }, [items, daily]);

  const compute = useMemo<CartesianSpec | null>(() => {
    const known = items.filter((i) => i.compute_hours !== null);
    if (known.length === 0) return null;
    return {
      type: "cartesian", stack: "stacked", legend: "bottom", categories: known.map((i) => i.name),
      y: { title: "Hours", min: 0 },
      series: [
        { name: "Warehouses", kind: "bar", values: known.map((i) => i.warehouse_hours), format: fmtHours },
        { name: "Pool workers", kind: "bar", values: known.map((i) => i.serverless_hours), format: fmtHours },
      ],
    };
  }, [items]);

  const pools = useMemo<CartesianSpec | null>(() => {
    if (cloud.length === 0) return null;
    const providers = [...new Set(cloud.map((c) => c.provider))].sort();
    const slugs = [...new Map(cloud.map((c) => [c.slug, c.name])).entries()];
    return {
      type: "cartesian", stack: "stacked", legend: "bottom", categories: providers.map((p) => PROVIDER_LABELS[p] ?? p),
      y: { title: "Estimated cost (USD)", min: 0 },
      series: slugs.map(([slug, name]) => ({
        name, kind: "bar" as const,
        values: providers.map((p) => cloud.find((c) => c.slug === slug && c.provider === p)?.estimated_cost ?? null),
        format: fmtCost,
      })),
    };
  }, [cloud]);

  return (
    <div className="mb-8 grid gap-4">
      <Card title="Queries per day" note="SQL statements run, by workspace." icon={<Activity />} hue="blue">
        <VizChart spec={queries} ariaLabel="Queries per day by workspace" empty="No queries recorded in this period." />
      </Card>
      <div className="grid gap-4 lg:grid-cols-2">
        <Card title="Compute hours by workspace" note="Warehouse uptime plus pool worker uptime." icon={<Cpu />} hue="cyan">
          <VizChart spec={compute} ariaLabel="Compute hours by workspace" empty="No compute hours recorded in this period." />
        </Card>
        <Card title="Pool cost estimate by provider" note="Recorded worker uptime times the hourly price saved at launch." icon={<Coins />} hue="emerald">
          <VizChart spec={pools} ariaLabel="Pool cost estimate by provider" empty="No pool workers ran in this period." />
        </Card>
      </div>
    </div>
  );
}
