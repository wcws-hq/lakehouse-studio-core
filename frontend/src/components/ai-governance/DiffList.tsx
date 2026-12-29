// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { ArrowRight } from "lucide-react";
import type { DiffChange } from "./types";

/** The changes between two policies as the server's plain sentences, one per field. */
export default function DiffList({ changes, emptyText }: { changes: DiffChange[]; emptyText: string }) {
  if (changes.length === 0) return <p className="text-[13px] text-[var(--muted)]">{emptyText}</p>;
  return (
    <ul aria-label="Changes" className="space-y-1.5">
      {changes.map((c) => (
        <li key={c.path} className="flex items-start gap-2 rounded-md border border-[var(--divider)] bg-[var(--surface-2)] px-3 py-2">
          <ArrowRight size={14} aria-hidden className="mt-1 shrink-0 text-[var(--accent-text)]" />
          <div className="min-w-0">
            <div>{c.plain}</div>
            <div className="mono text-[12px] text-[var(--muted)]">{c.path}</div>
          </div>
        </li>
      ))}
    </ul>
  );
}
