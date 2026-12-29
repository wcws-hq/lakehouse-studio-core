// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useCallback, useEffect, useState, type ReactNode } from "react";
import { ChevronUp } from "lucide-react";
import { HUES, IconTile, cx, type Hue } from "@/components/shell";

/** A stable accent hue for a space, so each one keeps its own color in lists and cards. */
export function spaceHue(id: string): Hue {
  let h = 0;
  for (const ch of id) h = (h * 31 + ch.charCodeAt(0)) >>> 0;
  return HUES[h % HUES.length];
}

/** Signal bars that show how often a space is used. */
export function UsageBars({ count }: { count: number }) {
  const level = count >= 30 ? 4 : count >= 10 ? 3 : count >= 3 ? 2 : count >= 1 ? 1 : 0;
  return (
    <span className="inline-flex h-3 items-end gap-[1px]" title={`${count} conversation${count === 1 ? "" : "s"}`} aria-label={`${count} conversations`}>
      {[4, 6, 9, 12].map((h, i) => <span key={h} style={{ height: h }} className={cx("w-[2px] rounded-[1px]", i < level ? "bg-[var(--accent-text)]" : "bg-[var(--line-strong)]")} />)}
    </span>
  );
}

/** Persists a UI preference in localStorage. Reads after mount so server and client render the same first frame. */
export function useStored<T>(key: string, initial: T): [T, (v: T) => void] {
  const [value, setValue] = useState<T>(initial);
  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect
    try { const raw = localStorage.getItem(key); if (raw !== null) setValue(JSON.parse(raw) as T); } catch { /* keep the default */ }
  }, [key]);
  const set = useCallback((v: T) => {
    setValue(v);
    try { localStorage.setItem(key, JSON.stringify(v)); } catch { /* storage unavailable */ }
  }, [key]);
  return [value, set];
}

/** Collapsible titled block for filter panels. */
export function FilterSection({ title, children, defaultOpen = true }: { title: string; children: ReactNode; defaultOpen?: boolean }) {
  const [open, setOpen] = useState(defaultOpen);
  return (
    <section className="border-b border-[var(--divider)] py-3 first:pt-0 last:border-b-0">
      <button type="button" aria-expanded={open} onClick={() => setOpen((o) => !o)} className="flex h-6 w-full cursor-pointer items-center text-left font-semibold hover:text-[var(--accent-text)]">
        <span className="flex-1">{title}</span>
        <ChevronUp size={16} className={cx("text-[var(--muted)] transition-transform", !open && "rotate-180")} />
      </button>
      {open && <div className="mt-2 space-y-1.5">{children}</div>}
    </section>
  );
}

/** Section title with an optional subtitle and a trailing action, as used in the Configure panel. */
export function Heading({ title, subtitle, action }: { title: string; subtitle?: string; action?: ReactNode }) {
  return (
    <div className="flex items-start gap-3">
      <div className="min-w-0 flex-1">
        <h3 className="text-[16px] font-semibold leading-6">{title}</h3>
        {subtitle && <p className="mt-0.5 text-[var(--muted)]">{subtitle}</p>}
      </div>
      {action}
    </div>
  );
}

/** One entry of a knowledge list (source, example, expression, join): tinted icon, text that opens the editor, optional trailing action. */
export function ListRow({ icon, hue = "blue", onClick, disabled, action, children }: { icon: ReactNode; hue?: Hue; onClick: () => void; disabled?: boolean; action?: ReactNode; children: ReactNode }) {
  return (
    <li className="flex min-h-[54px] items-center gap-3 rounded-lg border border-[var(--divider)] bg-[var(--surface-2)] px-3 py-2 transition-colors hover:border-[var(--line-strong)]">
      <IconTile icon={icon} hue={hue} size="md" />
      <button type="button" disabled={disabled} onClick={onClick} className="min-w-0 flex-1 cursor-pointer text-left disabled:cursor-default">{children}</button>
      {action}
    </li>
  );
}
