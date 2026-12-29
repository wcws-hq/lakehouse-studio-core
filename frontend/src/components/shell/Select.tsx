// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useCallback, useId, useRef, useState, type KeyboardEvent, type ReactNode } from "react";
import { Check, ChevronDown } from "lucide-react";
import { Popover } from "./Popover";
import { cx } from "./cx";

export type SelectOption<V extends string = string> = { value: V; label: ReactNode; disabled?: boolean; description?: ReactNode };

/** Dropdown single select, 32px high. For a handful of options; use Menu for actions. */
export function Select<V extends string = string>({ value, onChange, options, placeholder = "Select", disabled, invalid, className, menuClassName, prefix, "aria-label": aria }:
  { value: V | null | undefined; onChange: (v: V) => void; options: SelectOption<V>[]; placeholder?: string; disabled?: boolean; invalid?: boolean; className?: string; menuClassName?: string; prefix?: ReactNode; "aria-label"?: string }) {
  const [open, setOpen] = useState(false);
  const [cursor, setCursor] = useState(0);
  const btn = useRef<HTMLButtonElement>(null);
  const listId = useId();
  const current = options.find((o) => o.value === value);
  const close = useCallback(() => setOpen(false), []);
  const choose = (o: SelectOption<V>) => { if (o.disabled) return; onChange(o.value); setOpen(false); btn.current?.focus(); };
  const openMenu = () => { setCursor(Math.max(0, options.findIndex((o) => o.value === value))); setOpen(true); };

  const keys = (e: KeyboardEvent) => {
    if (!open) {
      if (e.key === "ArrowDown" || e.key === "ArrowUp" || e.key === "Enter" || e.key === " ") { e.preventDefault(); openMenu(); }
      return;
    }
    if (e.key === "ArrowDown") { e.preventDefault(); setCursor((c) => Math.min(options.length - 1, c + 1)); }
    else if (e.key === "ArrowUp") { e.preventDefault(); setCursor((c) => Math.max(0, c - 1)); }
    else if (e.key === "Enter" || e.key === " ") { e.preventDefault(); const o = options[cursor]; if (o) choose(o); }
    else if (e.key === "Tab") setOpen(false);
  };

  return (
    <>
      <button ref={btn} type="button" role="combobox" aria-expanded={open} aria-controls={listId} aria-label={aria} disabled={disabled}
        onClick={() => (open ? close() : openMenu())} onKeyDown={keys}
        className={cx("inline-flex h-8 min-w-[120px] cursor-pointer items-center gap-2 rounded border bg-[var(--surface-2)] px-3 text-left text-[13px] disabled:cursor-not-allowed disabled:opacity-50",
          invalid ? "border-[var(--err)]" : open ? "border-[var(--accent)] shadow-[0_0_0_3px_var(--ring)]" : "border-[var(--control-border)] hover:border-[var(--muted)]", className)}>
        {prefix}
        <span className={cx("min-w-0 flex-1 truncate", !current && "text-[var(--muted)]")}>{current ? current.label : placeholder}</span>
        <ChevronDown size={16} className="shrink-0 text-[var(--muted)]" />
      </button>
      <Popover anchorRef={btn} open={open} onClose={close} matchWidth className={cx("max-h-[320px] overflow-auto p-1", menuClassName)} style={{ minWidth: 160 }}>
        <div id={listId} role="listbox" aria-label={aria}>
          {options.map((o, i) => (
            <div key={o.value} role="option" aria-selected={o.value === value} aria-disabled={o.disabled || undefined}
              onMouseEnter={() => setCursor(i)} onClick={() => choose(o)}
              className={cx("flex min-h-8 cursor-pointer items-center gap-2 rounded-md px-2.5 py-1.5", i === cursor && "bg-[var(--hover)]", o.value === value && "text-[var(--accent-text)]", o.disabled && "cursor-not-allowed opacity-45")}>
              <span className="min-w-0 flex-1">
                <span className="block truncate">{o.label}</span>
                {o.description && <span className="block truncate text-[12px] font-normal text-[var(--muted)]">{o.description}</span>}
              </span>
              {o.value === value && <Check size={14} className="shrink-0 text-[var(--accent-text)]" />}
            </div>
          ))}
          {options.length === 0 && <div className="px-3 py-2 text-[var(--muted)]">No options</div>}
        </div>
      </Popover>
    </>
  );
}
