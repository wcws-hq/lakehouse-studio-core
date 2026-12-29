// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useRef, useState } from "react";
import { Keyboard } from "lucide-react";
import { IconButton, Popover } from "@/components/shell";
import { Kbd } from "../ui";

const PAGE_KEYS: [string[], string][] = [
  [["[", "]"], "Previous or next page"],
  [["J", "K"], "Next or previous page"],
  [["N", "P"], "Next or previous field"],
  [["E"], "Edit the selected field"],
];
const ALWAYS_KEYS: [string[], string][] = [
  [["PgUp", "PgDn"], "Previous or next page"],
  [["+", "-"], "Zoom in or out"],
  [["0"], "Fit the page width"],
  [["F"], "Show or hide fields"],
  [["B"], "Show or hide blocks"],
  [["T"], "Show or hide tables"],
  [["G"], "Show or hide figures"],
  [["Esc"], "Clear the selection"],
];

/** The "?" of the viewer: a button that lists its keyboard shortcuts. Embedded in the review screen the page and field keys belong to the review screen and are left out. */
export function ShortcutHint({ inline }: { inline: boolean }) {
  const btn = useRef<HTMLButtonElement>(null);
  const [open, setOpen] = useState(false);
  const rows = inline ? ALWAYS_KEYS : [...PAGE_KEYS, ...ALWAYS_KEYS];
  return (
    <>
      <IconButton ref={btn} label="Keyboard shortcuts" icon={<Keyboard />} active={open} onClick={() => setOpen((o) => !o)} />
      <Popover anchorRef={btn} open={open} onClose={() => setOpen(false)} ignore={[btn]} align="end" role="dialog" label="Keyboard shortcuts" className="w-[300px] p-3">
        <h2 className="mb-2 text-[13px] font-semibold">Keyboard shortcuts</h2>
        <dl className="grid grid-cols-[auto_minmax(0,1fr)] items-center gap-x-3 gap-y-1.5 text-[13px]">
          {rows.map(([keys, label]) => (
            <div key={label + keys.join("")} className="contents">
              <dt className="flex items-center gap-1">{keys.map((k) => <Kbd key={k}>{k}</Kbd>)}</dt>
              <dd className="text-[var(--muted)]">{label}</dd>
            </div>
          ))}
        </dl>
        <p className="mt-2 text-[12px] text-[var(--faint)]">Shortcuts pause while you type in a field.</p>
      </Popover>
    </>
  );
}
