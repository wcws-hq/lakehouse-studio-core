// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { useMemo } from "react";
import { cx } from "@/components/shell";
import { diffLines, renderPayload, type DiffLine } from "./diff";

const ROW: Record<DiffLine["kind"], string> = { same: "", del: "bg-[var(--err-bg)] text-[var(--err)]", add: "bg-[var(--ok-bg)] text-[var(--ok)]" };
const MARK: Record<DiffLine["kind"], string> = { same: " ", del: "-", add: "+" };

/** Line diff between what the target has now and what promotion would write. */
export function DiffView({ before, after }: { before: unknown; after: unknown }) {
  const lines = useMemo(() => diffLines(renderPayload(before), renderPayload(after)), [before, after]);
  const changed = lines.some((l) => l.kind !== "same");
  return (
    <div>
      <div className="mb-2 text-[12px] text-[var(--muted)]">{before === null || before === undefined ? "New in the target: every line is added." : changed ? "Lines starting with - are removed from the target, lines starting with + are added." : "Both sides are identical."}</div>
      <pre className="mono max-h-[50vh] overflow-auto rounded-lg border border-[var(--line)] bg-[var(--surface-1)] py-1.5 text-[12px] leading-5">
        {lines.map((l, i) => (
          <div key={i} className={cx("flex whitespace-pre-wrap break-all px-2", ROW[l.kind])}>
            <span aria-hidden className="w-4 shrink-0 select-none text-[var(--muted)]">{MARK[l.kind]}</span>
            <span>{l.text || " "}</span>
          </div>
        ))}
      </pre>
    </div>
  );
}
