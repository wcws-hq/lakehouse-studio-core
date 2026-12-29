// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { ArrowDown, ArrowUp } from "lucide-react";
import type { DataResult, FieldRef, Viz } from "../types";
import { aggRaw, fieldIndex, fieldValues, refLabel, toNumber } from "./aggregate";
import { formatValue } from "./format";
import { Message } from "./shared";

function pick(data: DataResult, ref: FieldRef, row: Viz["counter_row"]): unknown {
  const values = fieldValues(data, ref.field);
  if (ref.agg !== "none") return aggRaw(values, ref.agg);
  return (row === "last" ? values[values.length - 1] : values[0]) ?? null;
}

export default function CounterView({ viz, data }: { viz: Viz; data: DataResult }) {
  const ref = viz.y[0];
  if (!ref || fieldIndex(data, ref.field) < 0) return <Message>No data</Message>;

  const value = pick(data, ref, viz.counter_row);
  const text = value === null ? "N/A" : formatValue(value, ref.format);
  const compare = viz.counter_compare && fieldIndex(data, viz.counter_compare.field) >= 0 ? viz.counter_compare : null;
  const compareValue = compare ? pick(data, compare, viz.counter_row) : null;
  const nv = toNumber(value);
  const nc = toNumber(compareValue);
  const delta = nv !== null && nc !== null && nc !== 0 ? ((nv - nc) / Math.abs(nc)) * 100 : null;
  const up = delta !== null && delta >= 0;
  const chars = Math.max(text.length, 3);

  return (
    <div className="flex h-full w-full min-h-0 flex-col items-center justify-center gap-1 overflow-hidden px-2 text-center" style={{ containerType: "size" }}>
      <div className="max-w-full truncate font-semibold leading-none tabular-nums text-[var(--text)]" style={{ fontSize: `clamp(20px, min(${(92 / (chars * 0.62)).toFixed(2)}cqw, 34cqh), 120px)` }}>
        {text}
      </div>
      <div className="max-w-full truncate text-[12px] text-[var(--muted)]">{refLabel(ref)}</div>
      {compare && compareValue !== null && (
        <div className="mt-1 flex max-w-full items-center gap-1.5 text-[12px]">
          {delta !== null && (
            <span className="inline-flex items-center gap-0.5 font-medium tabular-nums" style={{ color: up ? "var(--ok)" : "var(--err)" }}>
              {up ? <ArrowUp size={12} /> : <ArrowDown size={12} />}
              {Math.abs(delta).toFixed(1)}%
            </span>
          )}
          <span className="truncate text-[var(--muted)]">vs {formatValue(compareValue, compare.format)}</span>
        </div>
      )}
    </div>
  );
}
