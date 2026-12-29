// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { cx } from "@/components/shell/cx";

/** "or" between the email form and the other ways in. */
export function OrDivider() {
  return (
    <div className="flex items-center gap-4 text-[12px] text-[var(--muted)]" role="separator">
      <span className="h-px flex-1 bg-[var(--border-soft)]" />or<span className="h-px flex-1 bg-[var(--border-soft)]" />
    </div>
  );
}

/** Marks the sign-in method this browser used last. Sits on the right edge of its button. */
export function LastUsedPill({ onPrimary }: { onPrimary?: boolean }) {
  return (
    <span className={cx("pointer-events-none absolute right-2.5 top-1/2 -translate-y-1/2 rounded-full px-2 py-0.5 text-[11px] font-medium leading-4",
      onPrimary ? "bg-white/20 text-current" : "bg-[var(--tag-bg)] text-[var(--muted)] shadow-[inset_0_0_0_1px_var(--line)]")}>
      Last used
    </span>
  );
}
