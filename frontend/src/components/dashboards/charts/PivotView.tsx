// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Fragment, useMemo } from "react";
import type { DataResult, Viz } from "../types";
import { buildPivot, hasField, refLabel } from "./aggregate";
import { formatValue } from "./format";
import { Message } from "./shared";

const HEAD_H = 28;
const headCell = "whitespace-nowrap border-b border-[var(--divider)] bg-[var(--raised)] px-2 font-medium text-[var(--text)]";
const bodyCell = "whitespace-nowrap border-b border-[var(--divider)] px-2 py-1 tabular-nums";

/** `label` names the table for assistive technology: it becomes a focusable, scrollable region with a hidden caption. */
export default function PivotView({ viz, data, label }: { viz: Viz; data: DataResult; label?: string }) {
  const pivot = useMemo(() => buildPivot(data, viz), [data, viz]);
  const rowRefs = viz.pivot_rows.filter((r) => hasField(data, r));
  const colRefs = viz.pivot_cols.filter((r) => hasField(data, r));
  const valRefs = viz.pivot_values.filter((r) => hasField(data, r));
  if (pivot.rowHeads.length === 0 || valRefs.length === 0) return <Message>No data</Message>;

  const hasCols = colRefs.length > 0;
  const multi = valRefs.length > 1;
  const totals = viz.pivot_totals;
  const colTotal = totals && hasCols;
  const stickyTop = (level: number) => ({ position: "sticky" as const, top: level * HEAD_H, height: HEAD_H });

  const valueCells = (values: unknown[], bold: boolean, key: string) =>
    values.map((v, i) => (
      <td key={`${key}-${i}`} className={`${bodyCell} text-right ${bold ? "bg-[var(--raised)] font-medium" : ""}`}>
        {formatValue(v, valRefs[i].format)}
      </td>
    ));

  return (
    <div className="h-full w-full min-h-0 overflow-auto" {...(label ? { role: "region", "aria-label": label, tabIndex: 0 } : {})}>
      <table className="w-full border-separate border-spacing-0 text-[12px]">
        {label && <caption className="sr-only">{label}</caption>}
        <thead>
          <tr>
            {rowRefs.map((r) => (
              <th key={r.field} rowSpan={hasCols && multi ? 2 : 1} className={`${headCell} z-[1] text-left`} style={stickyTop(0)}>
                {refLabel(r)}
              </th>
            ))}
            {hasCols
              ? [
                  ...pivot.colHeads.map((h, i) => (
                    <th key={`c${i}`} colSpan={valRefs.length} className={`${headCell} z-[1] text-center`} style={stickyTop(0)}>
                      {h.join(" / ")}
                    </th>
                  )),
                  ...(colTotal
                    ? [
                        <th key="total" colSpan={valRefs.length} className={`${headCell} z-[1] text-center`} style={stickyTop(0)}>
                          Total
                        </th>,
                      ]
                    : []),
                ]
              : valRefs.map((v) => (
                  <th key={v.field + v.agg} className={`${headCell} z-[1] text-right`} style={stickyTop(0)}>
                    {refLabel(v)}
                  </th>
                ))}
          </tr>
          {hasCols && multi && (
            <tr>
              {[...pivot.colHeads, ...(colTotal ? [["Total"]] : [])].map((_, c) => (
                <Fragment key={c}>
                  {valRefs.map((v, i) => (
                    <th key={i} className={`${headCell} z-[1] text-right font-normal`} style={stickyTop(1)}>
                      {refLabel(v)}
                    </th>
                  ))}
                </Fragment>
              ))}
            </tr>
          )}
        </thead>
        <tbody>
          {pivot.rowHeads.map((heads, r) => {
            const prev = r > 0 ? pivot.rowHeads[r - 1] : null;
            let samePrefix = prev !== null;
            return (
              <tr key={r} className="hover:bg-[var(--hover)]">
                {heads.map((h, level) => {
                  samePrefix = samePrefix && prev![level] === h;
                  return (
                    <td key={level} className={`${bodyCell} text-left text-[var(--text)]`}>
                      {samePrefix && level < heads.length - 1 ? "" : h}
                    </td>
                  );
                })}
                {pivot.cells[r].map((values, c) => valueCells(values, false, `${r}-${c}`))}
                {colTotal && valueCells(pivot.rowTotals[r], true, `${r}-t`)}
              </tr>
            );
          })}
          {totals && (
            <tr>
              <td colSpan={rowRefs.length} className={`${bodyCell} bg-[var(--raised)] text-left font-medium text-[var(--text)]`}>
                Total
              </td>
              {hasCols ? pivot.colTotals.map((values, c) => valueCells(values, true, `t-${c}`)) : valueCells(pivot.grand, true, "t")}
              {colTotal && valueCells(pivot.grand, true, "g")}
            </tr>
          )}
        </tbody>
      </table>
    </div>
  );
}
