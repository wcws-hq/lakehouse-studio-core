// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import Link from "next/link";
import { ChevronRight } from "lucide-react";
import type { ReactNode } from "react";
import { cx } from "./cx";

export type Crumb = { label: ReactNode; href?: string };

/** Trail of ancestors ending in the current page. Items with an href are links; the last item is plain text. */
export function Breadcrumb({ items, className }: { items: Crumb[]; className?: string }) {
  return (
    <nav aria-label="Breadcrumb" className={cx("flex min-w-0 items-center gap-1 text-[13px]", className)}>
      {items.map((c, i) => {
        const last = i === items.length - 1;
        return (
          <span key={i} className="flex min-w-0 items-center gap-1">
            {c.href && !last ? <Link href={c.href} className="truncate text-[var(--link)] hover:underline">{c.label}</Link>
              : <span className="truncate" aria-current={last ? "page" : undefined}>{c.label}</span>}
            {!last && <ChevronRight size={14} className="shrink-0 text-[var(--muted)]" />}
          </span>
        );
      })}
    </nav>
  );
}
