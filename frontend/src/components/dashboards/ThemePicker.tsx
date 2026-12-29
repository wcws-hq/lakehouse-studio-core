// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useRef, useState } from "react";
import { ArrowDown, ArrowUp, Check, Palette, Plus, X } from "lucide-react";
import { CHART_THEMES, MAX_CUSTOM_COLORS, themePalette, useChartPalette, type ChartTheme } from "@/components/charts";
import { Button, IconButton, Popover, cx } from "@/components/shell";

const HEX = /^#[0-9a-f]{6}$/i;

function Swatches({ colors }: { colors: readonly string[] }) {
  return (
    <span className="flex h-3.5 shrink-0 overflow-hidden rounded-[4px] shadow-[0_0_0_1px_var(--line)]" aria-hidden>
      {colors.slice(0, 8).map((c, i) => <span key={i} className="w-3.5" style={{ background: c }} />)}
    </span>
  );
}

/** Editable palette: native color inputs, reorder, remove and add up to MAX_CUSTOM_COLORS. */
function CustomPalette({ colors, onChange }: { colors: string[]; onChange: (colors: string[]) => void }) {
  const move = (i: number, by: number) => {
    const next = [...colors];
    [next[i], next[i + by]] = [next[i + by], next[i]];
    onChange(next);
  };
  return (
    <div className="border-t border-[var(--divider)] px-3 py-2">
      <div className="mb-2 flex items-center gap-2">
        <span className="text-[12px] font-semibold text-[var(--muted)]">Palette</span>
        <span className="ml-auto text-[12px] text-[var(--muted)]">{colors.length} of {MAX_CUSTOM_COLORS}</span>
      </div>
      <div className="mb-2 flex h-5 overflow-hidden rounded" data-testid="theme-preview">
        {colors.map((c, i) => <span key={i} className="min-w-0 flex-1" style={{ background: c }} />)}
      </div>
      <ul className="flex flex-col gap-1">
        {colors.map((c, i) => (
          <li key={i} className="flex items-center gap-2">
            <input type="color" value={c} aria-label={`Color ${i + 1}`} onChange={(e) => onChange(colors.map((x, j) => (j === i ? e.target.value : x)))}
              className="h-6 w-8 cursor-pointer rounded border border-[var(--border)] bg-transparent p-0" />
            <span className="mono flex-1 text-[12px] uppercase text-[var(--muted)]">{c}</span>
            <IconButton size="sm" label={`Move color ${i + 1} up`} icon={<ArrowUp />} tooltip={false} disabled={i === 0} onClick={() => move(i, -1)} />
            <IconButton size="sm" label={`Move color ${i + 1} down`} icon={<ArrowDown />} tooltip={false} disabled={i === colors.length - 1} onClick={() => move(i, 1)} />
            <IconButton size="sm" label={`Remove color ${i + 1}`} icon={<X />} tooltip={false} disabled={colors.length === 1} onClick={() => onChange(colors.filter((_, j) => j !== i))} />
          </li>
        ))}
      </ul>
      <Button size="sm" className="mt-2" icon={<Plus />} disabled={colors.length >= MAX_CUSTOM_COLORS} onClick={() => onChange([...colors, colors[colors.length - 1]])}>Add color</Button>
    </div>
  );
}

/** Dashboard theme picker in a popover, so the canvas behind it shows each change as it is made. `coalesce` merges rapid edits into one undo step. */
export default function ThemePicker({ theme, onChange }: { theme: ChartTheme; onChange: (theme: ChartTheme, coalesce?: string) => void }) {
  const [open, setOpen] = useState(false);
  const anchor = useRef<HTMLSpanElement>(null);
  const appPalette = useChartPalette();

  const choose = (id: ChartTheme["id"]) => {
    if (id !== "custom") return onChange({ id });
    const seed = (theme.colors ?? themePalette(theme) ?? appPalette).filter((c) => HEX.test(c)).slice(0, MAX_CUSTOM_COLORS);
    onChange({ id, colors: seed.length > 0 ? seed : themePalette({ id: "vibrant" })!.slice(0, MAX_CUSTOM_COLORS) });
  };

  return (
    <>
      <span ref={anchor} className="inline-flex">
        <Button variant="ghost" icon={<Palette />} aria-haspopup="dialog" aria-expanded={open} onClick={() => setOpen((o) => !o)}>Theme</Button>
      </span>
      <Popover anchorRef={anchor} open={open} onClose={() => setOpen(false)} align="end" label="Dashboard theme" role="dialog" className="max-h-[80vh] w-[340px] overflow-auto">
        <div className="px-3 pb-1 pt-3 text-[12px] font-semibold uppercase tracking-wide text-[var(--muted)]">Dashboard theme</div>
        <ul role="radiogroup" aria-label="Theme" className="flex flex-col pb-1">
          {CHART_THEMES.map((t) => {
            const selected = theme.id === t.id;
            const colors = t.id === "custom" ? (theme.colors ?? []) : (t.colors ?? appPalette);
            return (
              <li key={t.id}>
                <button type="button" role="radio" aria-checked={selected} onClick={() => choose(t.id)}
                  className={cx("flex w-full cursor-pointer items-center gap-3 px-3 py-2 text-left hover:bg-[var(--hover)]", selected && "bg-[var(--accent-bg)]")}>
                  <span className="flex size-4 shrink-0 items-center justify-center text-[var(--accent-text)]">{selected && <Check size={16} />}</span>
                  <span className="min-w-0 flex-1">
                    <span className="block font-semibold">{t.label}</span>
                    <span className="block truncate text-[12px] text-[var(--muted)]">{t.description}</span>
                  </span>
                  {colors.length > 0 && <Swatches colors={colors} />}
                </button>
              </li>
            );
          })}
        </ul>
        {theme.id === "custom" && theme.colors && <CustomPalette colors={theme.colors} onChange={(colors) => onChange({ id: "custom", colors }, "theme-colors")} />}
      </Popover>
    </>
  );
}
