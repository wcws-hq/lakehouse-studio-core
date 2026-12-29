// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { Skeleton } from "@/components/shell";

/** Placeholder shaped like an open notebook: the title bar and three cells. Shown while the code and the notebook itself load. */
export default function NotebookSkeleton() {
  return (
    <div role="status" aria-label="Loading notebook" className="flex h-full min-h-0 flex-col bg-[var(--bg)]">
      <div className="flex h-12 shrink-0 items-center gap-3 border-b border-[var(--divider)] px-4">
        <Skeleton className="size-8 rounded-lg" />
        <Skeleton className="h-4 w-56" />
        <Skeleton className="ml-auto h-8 w-24 rounded" />
      </div>
      <div className="mx-auto flex w-[min(1099px,calc(100%-96px))] flex-col gap-4 pt-8">
        <Skeleton className="h-14 rounded-lg" />
        <Skeleton className="h-28 rounded-lg" />
        <Skeleton className="h-20 rounded-lg" />
      </div>
    </div>
  );
}
