// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState, type ReactNode } from "react";
import { Calendar, ChevronDown, Hash, Type } from "lucide-react";
import { cx } from "@/components/shell";
import type { DataResult } from "../types";

export type ColumnKind = "number" | "date" | "text";

export function columnKinds(data: DataResult | null): Record<string, ColumnKind> {
  const out: Record<string, ColumnKind> = {};
  if (!data) return out;
  data.columns.forEach((c, i) => {
    const v = data.rows.find((r) => r[i] !== null && r[i] !== undefined)?.[i];
    out[c] = typeof v === "number" ? "number" : typeof v === "string" && /^\d{4}-\d{2}-\d{2}([ T]|$)/.test(v) ? "date" : "text";
  });
  return out;
}

/** Column type icons in three hues so number, date and text fields tell apart at a glance. */
const KIND_HUE: Record<ColumnKind, string> = { number: "text-[var(--accent-4)]", date: "text-[var(--accent-5)]", text: "text-[var(--accent-3)]" };

export function KindIcon({ kind }: { kind: ColumnKind | undefined }) {
  const I = kind === "number" ? Hash : kind === "date" ? Calendar : Type;
  return <I size={14} className={cx("shrink-0", KIND_HUE[kind ?? "text"])} aria-hidden />;
}

/** Panel section with a bold 13px title on a 49px row, a trailing control and a hairline underneath. */
export function Section({ title, action, children, collapsible, defaultOpen = true }: { title: ReactNode; action?: ReactNode; children?: ReactNode; collapsible?: boolean; defaultOpen?: boolean }) {
  const [open, setOpen] = useState(defaultOpen);
  const showBody = children && (!collapsible || open);
  return (
    <section className="border-b border-[var(--divider)]">
      <div className={cx("flex min-h-[48px] items-center gap-2 px-4", collapsible && "cursor-pointer")} onClick={collapsible ? () => setOpen((o) => !o) : undefined}>
        <h3 className="flex-1 text-[13px] font-semibold leading-5">{title}</h3>
        {collapsible ? <ChevronDown size={16} className={cx("text-[var(--muted)] transition-transform", open && "rotate-180")} /> : action}
      </div>
      {showBody && <div className="px-4 pb-3">{children}</div>}
    </section>
  );
}

export function Switch({ checked, onChange, label }: { checked: boolean; onChange: (v: boolean) => void; label: string }) {
  return (
    <button type="button" role="switch" aria-checked={checked} aria-label={label} onClick={() => onChange(!checked)}
      className={cx("relative h-4 w-7 shrink-0 cursor-pointer rounded-full border transition-colors", checked ? "border-transparent bg-[image:var(--grad-primary)] shadow-[0_0_10px_-2px_var(--accent)]" : "border-[var(--control-border)] bg-transparent")}>
      <span className={cx("absolute top-[1px] size-3 rounded-full transition-all", checked ? "left-[13px] bg-[var(--on-grad)]" : "left-[1px] bg-[var(--muted)]")} />
    </button>
  );
}

export function CheckRow({ checked, onChange, children }: { checked: boolean; onChange: (v: boolean) => void; children: ReactNode }) {
  return (
    <label className="flex cursor-pointer items-center gap-2">
      <input type="checkbox" checked={checked} onChange={(e) => onChange(e.target.checked)} className="size-4" />
      <span>{children}</span>
    </label>
  );
}

export const PANEL_INPUT = "h-8 w-full min-w-0 rounded border border-[var(--control-border)] bg-[var(--surface-2)] px-2 text-[13px] outline-none transition-[border-color,box-shadow] hover:border-[var(--muted)] focus:border-[var(--accent)] focus:shadow-[0_0_0_3px_var(--ring)]";
