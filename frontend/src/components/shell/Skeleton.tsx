// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import type { CSSProperties } from "react";
import { cx } from "./cx";

/** Loading placeholder block with a slow shimmer. Size it with Tailwind classes (`h-4 w-32`); it never animates under reduced motion. */
export function Skeleton({ className, style }: { className?: string; style?: CSSProperties }) {
  return <span aria-hidden className={cx("ls-skeleton block", className)} style={style} />;
}

/** A few lines of placeholder text; the last line is shorter. */
export function SkeletonText({ lines = 3, className }: { lines?: number; className?: string }) {
  return (
    <div role="status" aria-label="Loading" className={cx("flex flex-col gap-2", className)}>
      {Array.from({ length: lines }, (_, i) => <Skeleton key={i} className="h-3" style={{ width: i === lines - 1 && lines > 1 ? "62%" : "100%" }} />)}
    </div>
  );
}
