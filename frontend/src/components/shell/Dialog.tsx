// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useId, useRef, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { X } from "lucide-react";
import { diag } from "@/lib/diagnostics";
import { IconButton } from "./IconButton";
import { cx } from "./cx";

/** Panels of the dialogs now open, oldest first; only the last one reacts to Escape and Tab. */
const openPanels: HTMLElement[] = [];

/** Puts a modal that is not a Dialog (the signed-out prompt) on top of the stack, so the dialogs under it stop reacting to Escape and Tab. Returns the function that takes it off again. */
export function joinDialogStack(panel: HTMLElement): () => void {
  openPanels.push(panel);
  return () => { openPanels.splice(openPanels.indexOf(panel), 1); };
}

/** Whether `panel` is the dialog on top, the only one that owns Escape and Tab. */
export function isTopDialog(panel: HTMLElement): boolean {
  return openPanels[openPanels.length - 1] === panel;
}

const TAB_STOPS = "a[href], button:not([disabled]), input:not([disabled]), textarea:not([disabled]), select:not([disabled]), [tabindex]:not([tabindex='-1'])";

/**
 * What Tab can land on inside `root`, in order. A radio group is one stop (its checked radio, or its first when none is checked): counting every radio would make a
 * group at the end of the dialog look like it has more stops after it, and Tab would walk out of the dialog instead of wrapping.
 */
export function tabStops(root: HTMLElement): HTMLElement[] {
  const seen = new Set<string>();
  const checked = new Set(
    [...root.querySelectorAll<HTMLInputElement>("input[type=radio]:checked")].map((r) => r.name),
  );
  return [...root.querySelectorAll<HTMLElement>(TAB_STOPS)].filter((el) => {
    if (!(el instanceof HTMLInputElement) || el.type !== "radio" || !el.name) return true;
    if (checked.has(el.name) ? !el.checked : seen.has(el.name)) return false;
    seen.add(el.name);
    return true;
  });
}

/**
 * Modal dialog. Mount it while it is open (`{open && <Dialog ...>}`).
 * Escape and a press on the backdrop call onClose; focus moves into the dialog and returns on close.
 */
export function Dialog({ title, onClose, children, footer, width = 480, description, className, dismissOnBackdrop = true }:
  { title: ReactNode; onClose: () => void; children: ReactNode; footer?: ReactNode; width?: number; description?: ReactNode; className?: string; dismissOnBackdrop?: boolean }) {
  const titleId = useId();
  const panel = useRef<HTMLDivElement>(null);
  const opener = useRef<HTMLElement | null>(typeof document === "undefined" ? null : (document.activeElement as HTMLElement | null)); // read while rendering: a child with autoFocus takes focus before any effect runs
  const onCloseRef = useRef(onClose);
  useEffect(() => { onCloseRef.current = onClose; });

  useEffect(() => {
    const prev = opener.current;
    const el = panel.current;
    if (!el) return;
    const leave = joinDialogStack(el);
    const heading = el.querySelector("h2")?.textContent?.trim() || "dialog";
    diag.breadcrumb("dialog", `open: ${heading}`);
    const first = el.querySelector<HTMLElement>("input:not([type=hidden]), textarea, select, [data-autofocus]");
    (first ?? el).focus();
    const key = (e: KeyboardEvent) => {
      if (!isTopDialog(el)) return; // a dialog stacked on top owns the keys
      if (e.key === "Escape" && !document.querySelector("[data-ls-popover]")) { e.stopPropagation(); onCloseRef.current(); } // an open list or menu takes the key first
      if (e.key === "Tab") {
        const f = tabStops(el);
        if (!f.length) return;
        const i = f.indexOf(document.activeElement as HTMLElement);
        if (e.shiftKey && i <= 0) { e.preventDefault(); f[f.length - 1].focus(); }
        else if (!e.shiftKey && (i < 0 || i === f.length - 1)) { e.preventDefault(); f[0].focus(); } // i < 0: focus was lost (a disabled field, a removed button) and sits on the page behind
      }
    };
    document.addEventListener("keydown", key);
    return () => { document.removeEventListener("keydown", key); leave(); diag.breadcrumb("dialog", `close: ${heading}`); prev?.focus?.(); };
  }, []);

  if (typeof document === "undefined") return null;
  return createPortal(
    <div className="ls-fade fixed inset-0 z-[70] flex items-start justify-center bg-[var(--overlay)] px-4 pt-[12vh] backdrop-blur-[6px]"
      onMouseDown={(e) => { if (dismissOnBackdrop && e.target === e.currentTarget) onClose(); }}>
      <div ref={panel} role="dialog" aria-modal="true" aria-labelledby={titleId} tabIndex={-1} style={{ width }}
        className={cx("ls-pop relative flex max-h-[76vh] max-w-full flex-col rounded-xl border border-[var(--line-strong)] bg-[var(--panel)] shadow-[var(--shadow-menu)] outline-none before:pointer-events-none before:absolute before:inset-x-8 before:-top-px before:h-px before:bg-[linear-gradient(90deg,transparent,var(--accent),var(--accent-2),transparent)] before:opacity-70", className)}>
        <div className="flex items-start gap-3 px-6 pb-2 pt-5">
          <div className="min-w-0 flex-1">
            <h2 id={titleId} className="text-[16px] font-semibold leading-6 tracking-tight">{title}</h2>
            {description && <p className="mt-0.5 text-[var(--muted)]">{description}</p>}
          </div>
          <IconButton label="Close" icon={<X />} size="sm" tooltip={false} onClick={onClose} className="-mr-2" />
        </div>
        <div className="min-h-0 flex-1 overflow-auto px-6 py-3">{children}</div>
        {footer && <div className="mt-2 flex justify-end gap-2 rounded-b-xl border-t border-[var(--divider)] bg-[var(--surface-1)] px-6 py-3.5">{footer}</div>}
      </div>
    </div>,
    document.body,
  );
}
