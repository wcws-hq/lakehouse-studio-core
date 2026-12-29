// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Bold, Italic, Link2, List, ListOrdered, X } from "lucide-react";
import { useRef, useState } from "react";
import { IconButton, Popover, cx } from "@/components/shell";
import { DOMAIN_COLORS, DOMAIN_ICONS, DomainTile } from "./bits";

const FRAME = "rounded border border-[var(--control-border)] bg-[var(--surface-2)] transition-[border-color,box-shadow] hover:border-[var(--muted)] focus-within:border-[var(--accent)] focus-within:shadow-[0_0_0_3px_var(--ring)] focus-within:hover:border-[var(--accent)]";

/** Single-choice row used by the filter rail and the section editor. */
export function Radio({ checked, label, onClick, inline, icon, trailing }: { checked: boolean; label: React.ReactNode; onClick: () => void; inline?: boolean; icon?: React.ReactNode; trailing?: React.ReactNode }) {
  return (
    <button type="button" role="radio" aria-checked={checked} onClick={onClick} className={cx("group flex cursor-pointer items-center gap-2 py-1 text-left text-[13px] leading-5", !inline && "w-full")}>
      <span className={cx("grid size-4 shrink-0 place-items-center rounded-full border transition-colors", checked ? "border-[var(--accent)] bg-[var(--accent)] shadow-[0_0_10px_-2px_var(--accent)]" : "border-[var(--control-border)] group-hover:border-[var(--muted)]")}>
        {checked && <span className="size-1.5 rounded-full bg-[var(--accent-fg)]" />}
      </span>
      {icon}<span className="min-w-0 flex-1 truncate">{label}</span>{trailing}
    </button>
  );
}

/** Checkbox row with the accent color. */
export function CheckRow({ checked, label, onChange, icon }: { checked: boolean; label: React.ReactNode; onChange: (v: boolean) => void; icon?: React.ReactNode }) {
  return (
    <label className="flex cursor-pointer items-center gap-2 py-1 text-[13px] leading-5">
      <input type="checkbox" checked={checked} onChange={(e) => onChange(e.target.checked)} className="size-4 cursor-pointer accent-[var(--accent)]" />{icon}{label}
    </label>
  );
}

/** Free-text multi-value input: Enter or comma adds a chip, Backspace on an empty box removes the last one. */
export function ChipInput({ value, onChange, placeholder, label }: { value: string[]; onChange: (v: string[]) => void; placeholder: string; label: string }) {
  const [text, setText] = useState("");
  const add = () => {
    const t = text.trim().replace(/,$/, "");
    if (t && !value.includes(t)) onChange([...value, t]);
    setText("");
  };
  return (
    <div className={cx("flex min-h-8 flex-wrap items-center gap-1 px-2 py-1", FRAME)}>
      {value.map((v) => (
        <span key={v} className="inline-flex h-6 items-center gap-1 rounded-md bg-[var(--accent-bg)] pl-2 pr-1 text-[13px] text-[var(--accent-text)] shadow-[inset_0_0_0_1px_var(--accent-line)]">{v}
          <button type="button" aria-label={`Remove ${v}`} onClick={() => onChange(value.filter((x) => x !== v))} className="grid size-4 cursor-pointer place-items-center rounded text-[var(--accent-text)] hover:bg-[var(--hover)]"><X size={12} /></button>
        </span>
      ))}
      <input value={text} aria-label={label} placeholder={value.length ? "" : placeholder} onChange={(e) => setText(e.target.value)} onBlur={add}
        onKeyDown={(e) => {
          if (e.key === "Enter" || e.key === ",") { e.preventDefault(); add(); }
          else if (e.key === "Backspace" && !text && value.length) onChange(value.slice(0, -1));
        }}
        className="h-6 min-w-[120px] flex-1 bg-transparent px-1 text-[13px] outline-none placeholder:text-[var(--muted)]" />
    </div>
  );
}

/** Textarea with a small Markdown toolbar. The text is stored as Markdown and rendered the same way on cards and previews. */
export function MarkdownEditor({ value, onChange, placeholder }: { value: string; onChange: (v: string) => void; placeholder?: string }) {
  const ref = useRef<HTMLTextAreaElement>(null);
  function wrap(before: string, after = before, fallback = "text") {
    const el = ref.current;
    if (!el) return;
    const { selectionStart: s, selectionEnd: e } = el;
    const sel = value.slice(s, e) || fallback;
    onChange(value.slice(0, s) + before + sel + after + value.slice(e));
    requestAnimationFrame(() => { el.focus(); el.setSelectionRange(s + before.length, s + before.length + sel.length); });
  }
  function prefix(p: (i: number) => string) {
    const el = ref.current;
    if (!el) return;
    const start = value.lastIndexOf("\n", el.selectionStart - 1) + 1;
    const endIdx = value.indexOf("\n", el.selectionEnd);
    const end = endIdx === -1 ? value.length : endIdx;
    const block = value.slice(start, end).split("\n").map((l, i) => p(i) + l).join("\n");
    onChange(value.slice(0, start) + block + value.slice(end));
    requestAnimationFrame(() => el.focus());
  }
  return (
    <div className={cx("overflow-hidden", FRAME)}>
      <div className="flex h-9 items-center gap-1 border-b border-[var(--divider)] bg-[var(--raised)] px-2">
        <IconButton size="sm" label="Bold" icon={<Bold />} onClick={() => wrap("**")} />
        <IconButton size="sm" label="Italic" icon={<Italic />} onClick={() => wrap("_")} />
        <IconButton size="sm" label="Bulleted list" icon={<List />} onClick={() => prefix(() => "- ")} />
        <IconButton size="sm" label="Numbered list" icon={<ListOrdered />} onClick={() => prefix((i) => `${i + 1}. `)} />
        <IconButton size="sm" label="Link" icon={<Link2 />} onClick={() => wrap("[", "](https://)", "link text")} />
      </div>
      <textarea ref={ref} value={value} onChange={(e) => onChange(e.target.value)} placeholder={placeholder} rows={6} aria-label="Description"
        className="block h-[140px] w-full resize-none bg-transparent px-3 py-2 text-[13px] leading-5 outline-none placeholder:text-[var(--muted)]" />
    </div>
  );
}

/** Icon and color picker for a domain. */
export function IconPicker({ icon, color, onChange }: { icon: string; color: string; onChange: (icon: string, color: string) => void }) {
  const [open, setOpen] = useState(false);
  const anchor = useRef<HTMLButtonElement>(null);
  return (
    <>
      <button ref={anchor} type="button" aria-label="Choose icon and color" aria-expanded={open} onClick={() => setOpen((o) => !o)} className="cursor-pointer rounded-lg border border-[var(--control-border)] bg-[var(--surface-2)] p-0.5 hover:border-[var(--muted)] focus-visible:shadow-[0_0_0_3px_var(--ring)]">
        <DomainTile icon={icon} color={color} size={28} />
      </button>
      <Popover anchorRef={anchor} open={open} onClose={() => setOpen(false)} className="w-[236px] p-3" label="Icon and color">
        <div className="grid grid-cols-6 gap-1">
          {Object.keys(DOMAIN_ICONS).map((k) => {
            const I = DOMAIN_ICONS[k];
            return <button key={k} type="button" aria-label={k} aria-pressed={k === icon} onClick={() => onChange(k, color)} className={cx("grid size-8 cursor-pointer place-items-center rounded hover:bg-[var(--hover)]", k === icon && "bg-[var(--selected)]")}><I size={16} /></button>;
          })}
        </div>
        <div className="mt-3 flex flex-wrap gap-2 border-t border-[var(--divider)] pt-3">
          {DOMAIN_COLORS.map((c) => (
            <button key={c} type="button" aria-label={`Color ${c}`} aria-pressed={c === color} onClick={() => onChange(icon, c)} style={{ background: c }}
              className={cx("size-5 cursor-pointer rounded-full transition-transform hover:scale-110", c === color && "ring-2 ring-[var(--text)] ring-offset-2 ring-offset-[var(--panel)]")} />
          ))}
        </div>
      </Popover>
    </>
  );
}
