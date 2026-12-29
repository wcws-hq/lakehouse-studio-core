// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Check } from "lucide-react";
import { cx } from "@/components/shell";
import { ENV_COLORS } from "./envColor";
import type { EnvColor } from "./types";

/** Six color tags as round swatches; the chosen one carries a check mark and a ring in its own color. */
export function ColorPicker({ value, onChange }: { value: EnvColor; onChange: (c: EnvColor) => void }) {
  return (
    <div role="radiogroup" aria-label="Color" className="flex gap-2.5">
      {ENV_COLORS.map((c) => {
        const on = value === c.id;
        return (
          <button key={c.id} type="button" role="radio" aria-checked={on} aria-label={c.label} title={c.label} onClick={() => onChange(c.id)}
            style={{ background: c.css, boxShadow: on ? `0 0 0 2px var(--bg), 0 0 0 4px ${c.css}, 0 0 16px -2px ${c.css}` : undefined }}
            className={cx("flex size-7 cursor-pointer items-center justify-center rounded-full text-[var(--accent-fg)] hover:scale-110", on ? "scale-105" : "opacity-80 hover:opacity-100")}>
            {on && <Check size={14} strokeWidth={3} />}
          </button>
        );
      })}
    </div>
  );
}
