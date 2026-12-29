// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { useCallback, useEffect, useRef, useState, type CSSProperties, type KeyboardEvent, type ReactNode } from "react";
import { ChevronRight } from "lucide-react";
import { Popover } from "./Popover";
import { cx } from "./cx";

type MenuItem = {
  type?: "item";
  label: ReactNode;
  icon?: ReactNode;
  /** Runs when the item is chosen. */
  onSelect?: () => void;
  /** Navigates with the Next router instead of calling onSelect. */
  href?: string;
  shortcut?: string;
  danger?: boolean;
  disabled?: boolean;
  /** Opens a submenu on hover, click or ArrowRight. */
  items?: MenuEntry[];
  /** Second muted line under the label; makes the row taller. */
  description?: ReactNode;
  /** Trailing adornment, for example an external-link icon. */
  trailing?: ReactNode;
};
export type MenuEntry = MenuItem | { type: "separator" } | { type: "label"; label: ReactNode };

const ITEM = "flex w-full items-center gap-0 rounded-md px-2.5 text-left text-[13px] outline-none";

function focusSibling(e: KeyboardEvent<HTMLElement>, dir: 1 | -1) {
  const root = e.currentTarget.closest("[role=menu]");
  if (!root) return;
  const items = [...root.querySelectorAll<HTMLElement>(":scope > [role=menuitem]:not([aria-disabled=true]), :scope > div > [role=menuitem]:not([aria-disabled=true])")];
  const i = items.indexOf(e.currentTarget);
  items[(i + dir + items.length) % items.length]?.focus();
}

function Row({ item, onClose, returnFocus }: { item: MenuItem; onClose: () => void; returnFocus?: () => void }) {
  const ref = useRef<HTMLElement | null>(null);
  const [sub, setSub] = useState(false);
  const hasSub = !!item.items?.length;
  const tone = item.danger ? "text-[var(--err)]" : "text-[var(--text)]";
  const cls = cx(ITEM, item.description ? "min-h-[52px] py-2" : "h-8", tone, item.disabled ? "cursor-not-allowed opacity-45" : item.danger ? "hover:bg-[var(--err-bg)] focus:bg-[var(--err-bg)]" : "group/mi hover:bg-[var(--hover)] focus:bg-[var(--hover)]");
  const inner = (
    <>
      {item.icon !== undefined && <span className={cx("mr-2.5 flex shrink-0 items-center [&_svg]:size-4", item.danger ? "text-[var(--err)]" : "text-[var(--muted)] group-hover/mi:text-[var(--text)] group-focus/mi:text-[var(--text)]")}>{item.icon}</span>}
      <span className="min-w-0 flex-1">
        <span className="block truncate">{item.label}</span>
        {item.description && <span className="block truncate text-[12px] text-[var(--muted)]">{item.description}</span>}
      </span>
      {item.shortcut && <span className="ml-6 text-[12px] text-[var(--muted)]">{item.shortcut}</span>}
      {item.trailing}
      {hasSub && <ChevronRight size={16} className="ml-4 text-[var(--muted)]" />}
    </>
  );
  const keys = (e: KeyboardEvent<HTMLElement>) => {
    if (e.key === "ArrowDown") { e.preventDefault(); focusSibling(e, 1); }
    else if (e.key === "ArrowUp") { e.preventDefault(); focusSibling(e, -1); }
    else if (e.key === "ArrowRight" && hasSub) { e.preventDefault(); setSub(true); }
    else if (e.key === "ArrowLeft" && sub) { e.preventDefault(); setSub(false); }
  };
  const common = {
    role: "menuitem" as const,
    "aria-disabled": item.disabled || undefined,
    tabIndex: -1,
    onKeyDown: keys,
    onMouseEnter: () => { if (hasSub && !item.disabled) setSub(true); },
    className: cls,
  };
  const choose = () => {
    if (item.disabled) return;
    if (hasSub) { setSub(true); return; }
    returnFocus?.(); // the row is about to unmount: a dialog the action opens takes the trigger as the place to return to
    item.onSelect?.();
    onClose();
  };
  return (
    <div>
      {item.href && !item.disabled && !hasSub ? (
        <Link href={item.href} ref={(el) => { ref.current = el; }} {...common} onClick={onClose}>{inner}</Link>
      ) : (
        <button type="button" ref={(el) => { ref.current = el; }} {...common} onClick={choose}>{inner}</button>
      )}
      {hasSub && (
        <Popover anchorRef={ref} open={sub} onClose={() => setSub(false)} side="right" sideTop={5} className="min-w-[200px]">
          <MenuList items={item.items!} onClose={onClose} returnFocus={returnFocus} />
        </Popover>
      )}
    </div>
  );
}

export function MenuList({ items, onClose, autoFocus, returnFocus }: { items: MenuEntry[]; onClose: () => void; autoFocus?: boolean; returnFocus?: () => void }) {
  const root = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (autoFocus) root.current?.focus({ preventScroll: true });
  }, [autoFocus]);
  // Focus starts on the menu itself; the arrow keys then move onto the first or last item.
  const enter = (e: KeyboardEvent<HTMLDivElement>) => {
    if (e.target !== e.currentTarget) return;
    const all = [...e.currentTarget.querySelectorAll<HTMLElement>("[role=menuitem]:not([aria-disabled=true])")];
    if (e.key === "ArrowDown") { e.preventDefault(); all[0]?.focus(); }
    else if (e.key === "ArrowUp") { e.preventDefault(); all[all.length - 1]?.focus(); }
  };
  return (
    <div ref={root} role="menu" tabIndex={-1} onKeyDown={enter} className="p-1 outline-none">
      {items.map((it, i) => {
        if (it.type === "separator") return <div key={i} role="separator" className="mx-1 my-1 h-px bg-[var(--line)]" />;
        if (it.type === "label") return <div key={i} className="px-2.5 pb-1 pt-2 text-[12px] text-[var(--muted)]">{it.label}</div>;
        return <Row key={i} item={it} onClose={onClose} returnFocus={returnFocus} />;
      })}
    </div>
  );
}

/**
 * Dropdown menu. `trigger` is any element; clicking it toggles the menu.
 * Items may be links, actions, separators, section labels and nested submenus.
 */
export function Menu({ trigger, items, align = "start", side = "bottom", sideTop, sideGap, className, style, triggerClassName, width, disabled }:
  { trigger: ReactNode; items: MenuEntry[]; align?: "start" | "end"; side?: "bottom" | "right"; sideTop?: number; sideGap?: number; className?: string; style?: CSSProperties; triggerClassName?: string; width?: number; disabled?: boolean }) {
  const [open, setOpen] = useState(false);
  const anchor = useRef<HTMLSpanElement>(null);
  const close = useCallback(() => setOpen(false), []);
  return (
    <>
      <span ref={anchor} className={cx("inline-flex", triggerClassName)} onClick={() => { if (!disabled) setOpen((o) => !o); }}
        onKeyDown={(e) => { if (e.key === "ArrowDown" && !disabled) { e.preventDefault(); setOpen(true); } }}>
        {trigger}
      </span>
      <Popover anchorRef={anchor} open={open} onClose={close} align={align} side={side} sideTop={sideTop} sideGap={sideGap} className={cx("min-w-[200px]", className)} style={width ? { width, ...style } : style}>
        <MenuList items={items} onClose={close} autoFocus returnFocus={() => anchor.current?.querySelector<HTMLElement>("button, a[href], [tabindex]")?.focus()} />
      </Popover>
    </>
  );
}
