// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { EmptyState, StatusDot, Table, type BadgeTone, type Column } from "@/components/shell";
import type { Frame } from "./shared";

const STATUS_TONE: Record<string, BadgeTone> = { PRESENT: "ok", NULL_VALUE: "neutral", NOT_FOUND: "err", OUTSIDE_MAX_AGE: "warn" };

function cell(v: unknown) {
  if (v === null || v === undefined) return <span className="text-[var(--muted)]">null</span>;
  return typeof v === "object" ? JSON.stringify(v) : String(v);
}

/** Result rows with null cells muted; `statuses` (online lookups through the server) add a status dot per cell. */
export function ResultTable({ frame, statuses }: { frame: Frame; statuses?: string[][] | null }) {
  const columns: Column<unknown[]>[] = frame.columns.map((c, j) => ({
    key: c, header: c, className: "mono",
    cell: (r, i) => {
      const st = statuses?.[i]?.[j];
      return (
        <>
          {st && <StatusDot tone={STATUS_TONE[st] ?? "neutral"} title={st} className="mr-2" />}
          {cell(r[j])}
        </>
      );
    },
  }));
  return <Table columns={columns} rows={frame.rows} rowKey={(_, i) => String(i)} empty={<EmptyState compact art="search" title="The lookup returned no rows" />} />;
}
