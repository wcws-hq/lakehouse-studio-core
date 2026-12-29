// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { Input, Select } from "@/components/shell";
import { bestUnit, UNIT_OPTIONS, type Unit } from "./types";

/** What the input holds: a number in base units, null for "no limit", undefined while the text is not a valid amount. */
export type LimitValue = number | null | undefined;

function shown(value: number | null, factor: number): string {
  return value === null ? "" : String(Math.round((value / factor) * 1e6) / 1e6);
}

/** A limit typed in a unit that suits it (minutes or hours, MB or GB, thousands of rows). Empty means no limit; `onChange` gets the amount in base units. */
export default function LimitInput({ unit, value, onChange, label, disabled }: {
  unit: Unit; value: number | null; onChange: (v: LimitValue) => void; label: string; disabled?: boolean;
}) {
  const options = UNIT_OPTIONS[unit];
  const [idx, setIdx] = useState(() => bestUnit(unit, value));
  const [text, setText] = useState(() => shown(value, options[bestUnit(unit, value)].factor));
  const [invalid, setInvalid] = useState(false);

  function emit(nextText: string, nextIdx: number) {
    const raw = nextText.trim();
    const n = Number(raw);
    const bad = raw !== "" && (!Number.isFinite(n) || n <= 0);
    setInvalid(bad);
    if (bad) { onChange(undefined); return; }
    if (raw === "") { onChange(null); return; }
    const base = n * options[nextIdx].factor;
    onChange(unit === "usd" ? Math.round(base * 100) / 100 : Math.round(base));
  }

  return (
    <span className="inline-flex items-center gap-2">
      <Input wrapperClassName="w-[110px]" type="number" min={0} step="any" inputMode="decimal" className="tnum"
        aria-label={label} aria-invalid={invalid} invalid={invalid} disabled={disabled} placeholder="No limit" value={text}
        onChange={(e) => { setText(e.target.value); emit(e.target.value, idx); }} />
      {options.length > 1
        ? <Select aria-label={`${label} unit`} className="w-[150px]" disabled={disabled} value={String(idx)} options={options.map((o, i) => ({ value: String(i), label: o.label }))}
            onChange={(v) => { setIdx(Number(v)); emit(text, Number(v)); }} />
        : <span className="w-[150px] text-[13px] text-[var(--muted)]">{options[0].label}</span>}
    </span>
  );
}
