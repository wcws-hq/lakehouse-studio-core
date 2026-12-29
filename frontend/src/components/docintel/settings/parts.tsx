// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import type { ReactNode } from "react";

/** One setting: its name and explanation on the left, the control on the right. Stacks on a narrow screen. */
export function SettingRow({ label, hint, children, htmlFor }: { label: ReactNode; hint?: ReactNode; children: ReactNode; htmlFor?: string }) {
  return (
    <div className="flex items-start justify-between gap-6 border-t border-[var(--divider)] py-3 first:border-t-0 first:pt-0 last:pb-0 max-md:flex-col max-md:gap-2">
      <div className="min-w-0 max-w-[520px]">
        <label htmlFor={htmlFor} className="font-medium">{label}</label>
        {hint && <p className="mt-0.5 text-[12px] leading-5 text-[var(--muted)]">{hint}</p>}
      </div>
      <div className="flex shrink-0 items-center gap-2">{children}</div>
    </div>
  );
}
