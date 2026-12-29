// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useRef } from "react";
import { Keyboard } from "lucide-react";
import { Button, Popover } from "@/components/shell";
import { Kbd } from "../ui";

const GROUPS: { title: string; rows: { keys: string[]; label: string }[] }[] = [
  { title: "Decide", rows: [
    { keys: ["A"], label: "Accept the proposal" },
    { keys: ["Enter"], label: "Submit the corrections" },
    { keys: ["R"], label: "Reject with a reason" },
    { keys: ["E"], label: "Escalate" },
    { keys: ["S"], label: "Skip to the next item" },
    { keys: ["C"], label: "Claim the item" },
  ] },
  { title: "Move", rows: [
    { keys: ["J", "]"], label: "Next item" },
    { keys: ["K", "["], label: "Previous item" },
    { keys: ["N"], label: "Next field" },
    { keys: ["P"], label: "Previous field" },
    { keys: ["Tab"], label: "Move through fields and buttons" },
  ] },
  { title: "Edit", rows: [
    { keys: ["Enter"], label: "On a field: start editing; in the box: save" },
    { keys: ["Esc"], label: "Cancel the edit" },
    { keys: ["Ctrl", "Z"], label: "Undo the last edit (Cmd on a Mac)" },
    { keys: ["L"], label: "Choose the label" },
    { keys: ["M"], label: "Write a comment" },
    { keys: ["?"], label: "Show or hide this help" },
  ] },
];

/** The shortcuts of the review screen. Letters work when no text box has the focus. */
export function KeyboardHelp({ open, onOpenChange }: { open: boolean; onOpenChange: (v: boolean) => void }) {
  const anchor = useRef<HTMLButtonElement>(null);
  return (
    <>
      <Button ref={anchor} size="sm" icon={<Keyboard />} aria-expanded={open} aria-haspopup="dialog" onClick={() => onOpenChange(!open)}>Shortcuts</Button>
      <Popover anchorRef={anchor} open={open} onClose={() => onOpenChange(false)} align="end" ignore={[anchor]} role="dialog" label="Keyboard shortcuts" className="w-[440px] max-w-[calc(100vw-16px)] p-4">
        <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
          {GROUPS.map((g) => (
            <section key={g.title} aria-label={g.title} className={g.title === "Edit" ? "sm:col-span-2" : undefined}>
              <h3 className="mb-1.5 text-[12px] font-semibold uppercase tracking-wide text-[var(--muted)]">{g.title}</h3>
              <ul className="flex flex-col gap-1.5">
                {g.rows.map((r) => (
                  <li key={r.label} className="flex items-center gap-2 text-[13px]">
                    <span className="flex min-w-[64px] shrink-0 gap-1">{r.keys.map((k) => <Kbd key={k}>{k}</Kbd>)}</span>
                    <span className="text-[var(--muted)]">{r.label}</span>
                  </li>
                ))}
              </ul>
            </section>
          ))}
        </div>
        <p className="mt-3 text-[12px] text-[var(--muted)]">Letter keys are ignored while you type in a box or have a dialog open.</p>
      </Popover>
    </>
  );
}
