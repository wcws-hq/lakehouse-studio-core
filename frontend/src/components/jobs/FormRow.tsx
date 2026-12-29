// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { useId, type ReactNode } from "react";
import { cx } from "@/components/shell";

/** Label on the left, control on the right: the layout of the task configuration panel. */
export function FormRow({ label, hint, required, children, className }: { label: ReactNode; hint?: ReactNode; required?: boolean; children: ReactNode; className?: string }) {
  const labelId = useId();
  return (
    <div className={cx("grid grid-cols-[240px_minmax(0,1fr)] items-start gap-x-4 py-[5px] max-sm:grid-cols-1", className)}>
      <div id={labelId} className="pt-[7px] font-semibold leading-[18px] max-sm:pt-1">
        {label}{required && <span className="ml-0.5">*</span>}
      </div>
      <div role="group" aria-labelledby={labelId} className="min-w-0">
        {children}
        {hint && <div className="mt-1 text-[12px] leading-4 text-[var(--muted)]">{hint}</div>}
      </div>
    </div>
  );
}
