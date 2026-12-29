// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useRef, type ReactNode } from "react";
import { ChartActions, VizChart, type ChartHandle, type VizSpec } from "@/components/charts";
import type { Hue } from "@/components/shell";
import { Card } from "./ui";

export function ChartCard({ title, spec, icon, hue, height = 220 }: { title: string; spec: VizSpec | null; icon?: ReactNode; hue?: Hue; height?: number }) {
  const handle = useRef<ChartHandle>(null);
  return (
    <Card title={title} icon={icon} hue={hue} actions={<ChartActions handle={handle} spec={spec} name={title} />}>
      <div style={{ height }}><VizChart ref={handle} spec={spec} ariaLabel={title} /></div>
    </Card>
  );
}
