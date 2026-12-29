// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useRef, type ReactNode } from "react";
import { ChartActions, VizChart, type ChartHandle, type VizSpec } from "@/components/charts";
import type { Hue } from "@/components/shell";
import { Card } from "./ui";

/** A titled card around one chart with the shared PNG/CSV/full screen menu. `spec` null shows `empty`. */
export function ChartCard({ title, hint, icon, hue = "blue", spec, empty = "No data in this period.", height = 240, actions, className }:
  { title: string; hint?: ReactNode; icon?: ReactNode; hue?: Hue; spec: VizSpec | null; empty?: ReactNode; height?: number; actions?: ReactNode; className?: string }) {
  const handle = useRef<ChartHandle>(null);
  return (
    <Card title={title} hint={hint} icon={icon} hue={hue} className={className}
      actions={<>{actions}<ChartActions handle={handle} spec={spec} name={title} /></>}>
      <div style={{ height }}>
        <VizChart ref={handle} spec={spec} ariaLabel={title} empty={empty} />
      </div>
    </Card>
  );
}
