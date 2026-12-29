// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import Link from "next/link";
import type { ReactNode } from "react";
import { BookOpen } from "lucide-react";

/**
 * A link from a page to the part of the documentation that explains it: `<LearnMore doc="sql-editor" anchor="running-queries" />`
 * opens /help/sql-editor#running-queries. `doc` is a file name under docs/ without `.md`, `anchor` the id of one of its headings
 * (lower case, spaces as hyphens). Write both as string literals: `scripts/smoke.py` (check `help`) reads them from the source
 * and fails when the document or heading does not exist.
 */
export function LearnMore({ doc, anchor, children }: { doc: string; anchor?: string; children?: ReactNode }) {
  const hash = anchor ? "#" + anchor : "";
  return (
    <Link href={"/help/" + doc + hash} className="group inline-flex items-center gap-1 rounded text-[13px] text-[var(--accent-text)] hover:underline">
      <BookOpen size={14} aria-hidden className="transition-transform group-hover:-rotate-6 group-hover:scale-110" />{children ?? "Learn more"}
    </Link>
  );
}
