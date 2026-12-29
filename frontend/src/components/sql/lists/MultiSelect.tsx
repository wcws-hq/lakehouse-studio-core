// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useRef, useState, type ReactNode } from "react";
import { ChevronDown, Search } from "lucide-react";
import { Popover, cx } from "@/components/shell";
import { CHECK } from "./ListParts";

type MultiOption = { value: string; label: ReactNode; text?: string; group?: string; icon?: ReactNode };

/** Look of the compact filter buttons above tables: neutral, tinted while a filter is on, glowing while open. */
export const filterTrigger = (open: boolean, active: boolean) => cx(
  "inline-flex h-8 cursor-pointer items-center gap-2 rounded border px-3 text-left text-[13px]",
  open ? "border-[var(--accent)] bg-[var(--surface-2)] shadow-[0_0_0_3px_var(--ring)]"
    : active ? "border-[var(--accent-line)] bg-[var(--accent-bg)] text-[var(--accent-text)]"
      : "border-[var(--control-border)] bg-[var(--surface-2)] hover:border-[var(--muted)]");

/**
 * Dropdown with checkboxes and an optional search box. `variant="button"` is the compact filter button used above tables,
 * `variant="field"` fills its container (filter panels).
 */
export function MultiSelect({ label, options, value, onChange, searchable = true, variant = "button", placeholder, menuWidth, emptyText = "No matches", ariaLabel }: {
  label: string; options: MultiOption[]; value: string[]; onChange: (v: string[]) => void; searchable?: boolean;
  variant?: "button" | "field"; placeholder?: string; menuWidth?: number; emptyText?: string; ariaLabel?: string;
}) {
  const [open, setOpen] = useState(false);
  const [q, setQ] = useState("");
  const anchor = useRef<HTMLButtonElement>(null);
  const needle = q.trim().toLowerCase();
  const shown = needle ? options.filter((o) => (o.text ?? String(o.label)).toLowerCase().includes(needle)) : options;
  const toggle = (v: string) => onChange(value.includes(v) ? value.filter((x) => x !== v) : [...value, v]);
  const close = () => { setOpen(false); setQ(""); };
  const groups = [...new Set(shown.map((o) => o.group ?? ""))];
  const summary = value.length === 0 ? (placeholder ?? label) : value.length === 1 ? (options.find((o) => o.value === value[0])?.text ?? value[0]) : `${value.length} selected`;

  return (
    <>
      <button ref={anchor} type="button" aria-haspopup="listbox" aria-expanded={open} aria-label={ariaLabel ?? label}
        onClick={() => (open ? close() : setOpen(true))}
        className={cx(filterTrigger(open, variant === "button" && value.length > 0), variant === "field" && "w-full")}>
        <span className={cx("min-w-0 flex-1 truncate", variant === "field" && value.length === 0 && "text-[var(--muted)]")}>
          {variant === "button" && value.length > 0 ? `${label}: ${summary}` : summary}
        </span>
        <ChevronDown size={16} className="shrink-0 text-[var(--muted)]" />
      </button>
      <Popover anchorRef={anchor} open={open} onClose={close} matchWidth={variant === "field"} className="py-0" style={{ minWidth: menuWidth ?? 220, maxWidth: 420 }}>
        <div className="max-h-[360px] overflow-auto p-2" role="listbox" aria-multiselectable="true" aria-label={ariaLabel ?? label}>
          {searchable && (
            <div className="mb-2 flex h-8 items-center gap-2 rounded border border-[var(--accent)] bg-[var(--surface-1)] px-2 shadow-[0_0_0_3px_var(--ring)]">
              <Search size={16} className="shrink-0 text-[var(--muted)]" />
              <input autoFocus value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search" aria-label="Search options"
                className="h-full min-w-0 flex-1 bg-transparent outline-none placeholder:text-[var(--faint)]" />
            </div>
          )}
          {shown.length === 0 && <div className="px-2 py-2 text-[var(--muted)]">{emptyText}</div>}
          {groups.map((g) => (
            <div key={g}>
              {g && <div className="mt-1 border-t border-[var(--divider)] px-2 pb-1 pt-2 text-[12px] font-semibold uppercase tracking-wide text-[var(--muted)]">{g}</div>}
              {shown.filter((o) => (o.group ?? "") === g).map((o) => (
                <label key={o.value} role="option" aria-selected={value.includes(o.value)} className="flex min-h-8 cursor-pointer items-center gap-2 rounded-md px-2 hover:bg-[var(--hover)]">
                  <input type="checkbox" checked={value.includes(o.value)} onChange={() => toggle(o.value)} className={CHECK} />
                  <span className="flex min-w-0 items-center gap-2 truncate [&_svg]:size-4 [&_svg]:text-[var(--muted)]">{o.icon}{o.label}</span>
                </label>
              ))}
            </div>
          ))}
        </div>
      </Popover>
    </>
  );
}
