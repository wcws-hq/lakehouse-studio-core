// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { cx } from "@/components/shell";

/** Checkbox on a tinted card, for choosing several kinds of things with a one-line explanation each. */
export function CheckCard({ checked, onChange, label, description }: { checked: boolean; onChange: (v: boolean) => void; label: string; description?: string }) {
  return (
    <label className={cx("flex cursor-pointer items-start gap-2.5 rounded-lg border px-3 py-2.5 hover:border-[var(--muted)]", checked ? "border-[var(--accent-line)] bg-[var(--accent-bg)]" : "border-[var(--line)] bg-[var(--surface-1)]")}>
      <input type="checkbox" className="mt-0.5 size-4 shrink-0" checked={checked} onChange={(e) => onChange(e.target.checked)} />
      <span className="min-w-0">
        <span className="block font-medium leading-5">{label}</span>
        {description && <span className="block text-[12px] leading-4 text-[var(--muted)]">{description}</span>}
      </span>
    </label>
  );
}
