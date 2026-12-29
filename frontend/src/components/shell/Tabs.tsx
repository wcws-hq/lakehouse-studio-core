// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import type { KeyboardEvent, ReactNode } from "react";
import { cx } from "./cx";

export type TabItem<V extends string = string> = { value: V; label: ReactNode; count?: number; disabled?: boolean; href?: string };

/**
 * Underline tabs: 13px medium labels, 20px apart, 2px gradient underline with a soft glow on the active tab, 1px rule below.
 * Give each tab an `href` for route-based tabs, or use value/onChange for local state.
 * Keyboard: one Tab stop for the list (the active tab); the arrow keys, Home and End move focus between tabs, Enter or Space opens the focused one.
 */
export function Tabs<V extends string = string>({ tabs, value, onChange, className, trailing, "aria-label": label }:
  { tabs: TabItem<V>[]; value: V; onChange?: (v: V) => void; className?: string; trailing?: ReactNode; "aria-label"?: string }) {
  const stop = tabs.some((t) => t.value === value && !t.disabled) ? value : tabs.find((t) => !t.disabled)?.value;
  const moveFocus = (e: KeyboardEvent<HTMLDivElement>) => {
    const enabled = [...e.currentTarget.querySelectorAll<HTMLElement>('[role="tab"]:not([aria-disabled="true"]):not(:disabled)')];
    const at = enabled.indexOf(document.activeElement as HTMLElement);
    const to = e.key === "ArrowRight" ? at + 1 : e.key === "ArrowLeft" ? at - 1 : e.key === "Home" ? 0 : e.key === "End" ? enabled.length - 1 : null;
    if (at < 0 || to === null) return;
    e.preventDefault();
    enabled[(to + enabled.length) % enabled.length].focus();
  };
  return (
    <div className={cx("flex items-end border-b border-[var(--divider)]", className)}>
      <div role="tablist" aria-label={label} onKeyDown={moveFocus} className="flex min-w-0 gap-5 max-md:overflow-x-auto max-md:overflow-y-hidden max-md:[scrollbar-width:none]">
        {tabs.map((t) => {
          const active = t.value === value;
          const cls = cx("relative -mb-px inline-flex shrink-0 cursor-pointer items-center gap-1.5 whitespace-nowrap rounded-t-md px-1 pb-2 pt-1.5 text-[13px] font-medium leading-5 after:absolute after:inset-x-0 after:bottom-0 after:h-0.5 after:rounded-full after:transition-opacity",
            active ? "text-[var(--text)] after:bg-[image:var(--grad-primary)] after:opacity-100 after:shadow-[0_0_10px_var(--accent)]" : "text-[var(--muted)] after:bg-[var(--muted)] after:opacity-0 hover:text-[var(--text)] hover:after:opacity-40",
            t.disabled && "pointer-events-none opacity-45");
          const body = <>{t.label}{t.count !== undefined && <span className={cx("rounded-full px-1.5 text-[11px] font-normal leading-4", active ? "bg-[var(--accent-bg)] text-[var(--accent-text)]" : "bg-[var(--tag-bg)] text-[var(--muted)]")}>{t.count}</span>}</>;
          return t.href ? (
            <Link key={t.value} role="tab" aria-selected={active} aria-disabled={t.disabled || undefined} tabIndex={t.value === stop ? 0 : -1} href={t.href} className={cls}>{body}</Link>
          ) : (
            <button key={t.value} type="button" role="tab" aria-selected={active} disabled={t.disabled} tabIndex={t.value === stop ? 0 : -1} onClick={() => onChange?.(t.value)} className={cls}>{body}</button>
          );
        })}
      </div>
      {trailing && <div className="ml-auto pb-1">{trailing}</div>}
    </div>
  );
}
