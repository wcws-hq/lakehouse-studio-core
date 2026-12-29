// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import { ChevronDown, CircleAlert, Star } from "lucide-react";
import { api } from "@/app/lib";
import { Button, Dialog, Popover, SearchInput, toast } from "@/components/shell";
import Notice from "@/components/compute/Notice";
import { cx, useFetch } from "./ui";

/** Current time, refreshed every `intervalMs` while `active`. */
export function useNow(intervalMs: number, active = true) {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!active) return;
    const id = setInterval(() => setNow(Date.now()), intervalMs);
    return () => clearInterval(id);
  }, [intervalMs, active]);
  return now;
}

/** `useFetch` whose polling interval is chosen from the latest data (0 stops polling). */
export function useAdaptiveFetch<T>(path: string | null, intervalFor: (data: T | null) => number) {
  const [ms, setMs] = useState(() => intervalFor(null));
  const result = useFetch<T>(path, ms);
  const wanted = intervalFor(result.data);
  if (wanted !== ms) setMs(wanted);
  return result;
}

/** Button that opens a popover; `children` receives a close callback. */
function Dropdown({ label, children, align = "left", variant = "default", className, panelClassName }: {
  label: ReactNode; children: (close: () => void) => ReactNode; align?: "left" | "right";
  variant?: "default" | "primary"; className?: string; panelClassName?: string;
}) {
  const [open, setOpen] = useState(false);
  const anchor = useRef<HTMLSpanElement>(null);
  const close = useCallback(() => setOpen(false), []);
  return (
    <span ref={anchor} className={cx("inline-flex", className)}>
      <Button variant={variant} aria-expanded={open} aria-haspopup="menu" onClick={() => setOpen((o) => !o)} className="pl-3 pr-2"
        iconRight={<ChevronDown className={variant === "primary" ? undefined : "text-[var(--muted)]"} />}>
        {label}
      </Button>
      <Popover anchorRef={anchor} open={open} onClose={close} align={align === "right" ? "end" : "start"} className={cx("min-w-[160px] py-1", panelClassName)}>
        <div role="menu">{children(close)}</div>
      </Popover>
    </span>
  );
}

const menuItemCls = "flex h-8 w-full cursor-pointer items-center gap-2 whitespace-nowrap rounded-md px-3 text-left hover:bg-[var(--hover)] focus:bg-[var(--hover)] focus:outline-none";


export function MultiSelectMenu({ title, options, value, onChange }: {
  title: string; options: { value: string; label: string }[]; value: string[]; onChange: (v: string[]) => void;
}) {
  const names = options.filter((o) => value.includes(o.value)).map((o) => o.label);
  return (
    <Dropdown label={names.length === 0 ? title : names.length <= 2 ? `${title}: ${names.join(", ")}` : `${title}: ${names.length} selected`}>
      {() => (
        <>
          {options.map((o) => (
            <label key={o.value} className={menuItemCls}>
              <input type="checkbox" className="accent-[var(--accent)]" checked={value.includes(o.value)}
                onChange={(e) => onChange(e.target.checked ? [...value, o.value] : value.filter((v) => v !== o.value))} />
              {o.label}
            </label>
          ))}
          {value.length > 0 && <button type="button" className={cx(menuItemCls, "border-t border-[var(--divider)] text-[var(--accent-text)]")} onClick={() => onChange([])}>Clear</button>}
        </>
      )}
    </Dropdown>
  );
}

type FilterOption = { value: string; label: string; icon?: ReactNode };

function FilterPanel({ options, value, onChange, searchLabel, emptyText }: {
  options: FilterOption[]; value: string[]; onChange: (v: string[]) => void; searchLabel: string; emptyText: string;
}) {
  const [text, setText] = useState("");
  const needle = text.trim().toLowerCase();
  const shown = options.filter((o) => !needle || o.label.toLowerCase().includes(needle));
  return (
    <div className="w-[260px] p-1">
      <SearchInput autoFocus value={text} onValueChange={setText} placeholder={searchLabel} aria-label={searchLabel} wrapperClassName="w-full" />
      <div className="mt-1 max-h-[256px] overflow-auto">
        {shown.map((o) => (
          <label key={o.value} className={menuItemCls}>
            <input type="checkbox" className="accent-[var(--accent)]" checked={value.includes(o.value)}
              onChange={(e) => onChange(e.target.checked ? [...value, o.value] : value.filter((v) => v !== o.value))} />
            {o.icon && <span className="flex shrink-0 text-[var(--muted)] [&_svg]:size-4">{o.icon}</span>}
            <span className="min-w-0 flex-1 truncate">{o.label}</span>
          </label>
        ))}
        {shown.length === 0 && <div className="px-3 py-2 text-center text-[var(--muted)]">{emptyText}</div>}
      </div>
      {value.length > 0 && (
        <button type="button" className={cx(menuItemCls, "mt-1 border-t border-[var(--divider)] text-[var(--accent-text)]")} onClick={() => onChange([])}>Clear selection</button>
      )}
    </div>
  );
}

/** Multi-choice filter dropdown with a search box and one checkbox per option. */
export function FilterMenu({ title, options, value, onChange, searchLabel = "Search", emptyText = "No results found", align }: {
  title: string; options: FilterOption[]; value: string[]; onChange: (v: string[]) => void; searchLabel?: string; emptyText?: string; align?: "left" | "right";
}) {
  return (
    <Dropdown label={value.length ? `${title}: ${value.length}` : title} align={align}>
      {() => <FilterPanel options={options} value={value} onChange={onChange} searchLabel={searchLabel} emptyText={emptyText} />}
    </Dropdown>
  );
}

/** Modal that runs an async action and keeps the dialog open if it fails. */
export function ConfirmDialog({ title, message, confirmLabel, onConfirm, onCancel }: {
  title: string; message: ReactNode; confirmLabel: string; onConfirm: () => Promise<void>; onCancel: () => void;
}) {
  const [busy, setBusy] = useState(false);
  async function go() {
    setBusy(true);
    try { await onConfirm(); } catch (e) { toast.error(e); setBusy(false); }
  }
  return (
    <Dialog title={title} width={440} onClose={() => { if (!busy) onCancel(); }} dismissOnBackdrop={!busy}
      footer={
        <>
          <Button onClick={onCancel} disabled={busy}>Cancel</Button>
          <Button variant="danger" onClick={go} loading={busy} className="border-transparent! bg-[var(--err)]! text-[var(--accent-fg)]! hover:brightness-110">{confirmLabel}</Button>
        </>
      }>
      <div className="text-[var(--muted)]">{message}</div>
    </Dialog>
  );
}

export function FavoriteStar({ jobId, favorite, onChange, disabled }: { jobId: number; favorite: boolean; onChange: (fav: boolean) => void; disabled?: boolean }) {
  const [busy, setBusy] = useState(false);
  async function toggle() {
    setBusy(true);
    try {
      await api(`/api/jobs/${jobId}/favorite`, { method: "POST", body: JSON.stringify({ favorite: !favorite }) });
      onChange(!favorite);
    } catch { /* the star keeps its previous state when the request fails */ }
    finally { setBusy(false); }
  }
  return (
    <button type="button" onClick={toggle} disabled={busy || disabled} title={favorite ? "Remove from favorites" : "Add to favorites"}
      aria-pressed={favorite} className="grid h-6 w-6 cursor-pointer place-items-center rounded hover:bg-[var(--hover)] disabled:cursor-default disabled:hover:bg-transparent">
      <Star size={16} aria-hidden className={favorite ? "fill-[var(--warn)] text-[var(--warn)]" : "text-[var(--muted)]"} />
    </button>
  );
}

/** Shown where the server hid task settings and parameter values because the person can view the job but not manage it. */
export function RedactedNotice() {
  return (
    <Notice tone="info" className="mt-3">
      Some values are hidden because you can view this job but not manage it. Ask an owner or admin for Manage access.
    </Notice>
  );
}

export function ErrorBox({ children }: { children: ReactNode }) {
  return (
    <div role="alert" className="flex items-start gap-2 rounded-lg border border-[var(--accent-6-line)] bg-[var(--err-bg)] px-3 py-2 text-[var(--err)]">
      <CircleAlert size={16} aria-hidden className="mt-0.5 shrink-0" />
      <span className="min-w-0 break-words">{children}</span>
    </div>
  );
}
