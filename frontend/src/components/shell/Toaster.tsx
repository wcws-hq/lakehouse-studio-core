// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { CircleAlert, CircleCheck, Info, TriangleAlert, X, type LucideIcon } from "lucide-react";
import { useRouter } from "next/navigation";
import { useEffect, useRef, useState, type KeyboardEvent } from "react";
import { Button } from "./Button";
import { IconButton } from "./IconButton";
import { Spinner } from "./Spinner";
import { cx } from "./cx";
import { MAX_VISIBLE, NAVIGATE_EVENT, loadStoredToastPrefs, toast, toastHold, useToastPrefs, useToasts, useToastsPaused, type ToastItem, type ToastPosition } from "./toast";

const ICON: Record<Exclude<ToastItem["severity"], "loading">, LucideIcon> = { success: CircleCheck, info: Info, warning: TriangleAlert, error: CircleAlert };
const TONE: Record<ToastItem["severity"], string> = {
  success: "text-[var(--ok)]", info: "text-[var(--info)]", warning: "text-[var(--warn)]", error: "text-[var(--err)]", loading: "text-[var(--muted)]",
};
const BAR: Record<ToastItem["severity"], string> = {
  success: "bg-[var(--ok)]", info: "bg-[var(--info)]", warning: "bg-[var(--warn)]", error: "bg-[var(--err)]", loading: "bg-[var(--muted)]",
};

const PLACE: Record<ToastPosition, string> = {
  "bottom-right": "bottom-0 right-0 items-end",
  "bottom-left": "bottom-0 left-0 items-start",
  "bottom-center": "bottom-0 left-1/2 -translate-x-1/2 items-center",
  "top-right": "top-0 right-0 items-end",
  "top-left": "top-0 left-0 items-start",
  "top-center": "top-0 left-1/2 -translate-x-1/2 items-center",
};

function ToastCard({ item, paused }: { item: ToastItem; paused: boolean }) {
  const router = useRouter();
  const alert = item.severity === "error";
  const Icon = item.severity === "loading" ? null : ICON[item.severity];
  const { action } = item;

  const press = () => {
    if (!action) return;
    if (action.onClick?.() === false) return;
    if (action.href) router.push(action.href);
    toast.dismiss(item.id);
  };
  const onKeyDown = (e: KeyboardEvent) => {
    if (e.key === "Escape") { e.stopPropagation(); toast.dismiss(item.id); }
  };

  return (
    <div role={alert ? "alert" : "status"} aria-live={alert ? "assertive" : "polite"} aria-atomic data-severity={item.severity} data-toast-key={item.key}
      onKeyDown={onKeyDown} onClick={item.onOpen}
      className="ls-toast pointer-events-auto relative w-[380px] max-w-[calc(100vw-24px)] overflow-hidden rounded-lg border border-[var(--border)] bg-[var(--panel)] text-[var(--text)] shadow-[var(--shadow-menu)]">
      <div className="flex items-start gap-3 px-3 py-3">
        {Icon ? <Icon size={16} className={cx("mt-0.5 shrink-0", TONE[item.severity])} aria-hidden /> : <Spinner size={16} className="mt-0.5" label="Working" />}
        <div className="min-w-0 flex-1">
          <div className="max-h-40 overflow-auto whitespace-pre-wrap break-words font-semibold">
            {item.message}
            {item.count > 1 && <span className="ml-1.5 rounded-full bg-[var(--tag-bg)] px-1.5 text-[11px] font-normal text-[var(--muted)]" aria-label={`${item.count} times`}>{item.count}</span>}
          </div>
          {item.description && <div className="mt-0.5 max-h-32 overflow-auto whitespace-pre-wrap break-words text-[var(--muted)]">{item.description}</div>}
          {action && <div className="mt-2"><Button size="sm" variant="default" onClick={press}>{action.label}</Button></div>}
        </div>
        <IconButton label="Dismiss" icon={<X />} size="sm" tooltip={false} className="-mr-1 -mt-0.5" onClick={() => toast.dismiss(item.id)} />
      </div>
      {Number.isFinite(item.duration) && (
        <div key={item.revision} aria-hidden className={cx("ls-toast-progress absolute inset-x-0 bottom-0 h-0.5", BAR[item.severity])}
          style={{ animationDuration: `${item.duration}ms`, animationPlayState: paused ? "paused" : "running" }} />
      )}
    </div>
  );
}

/**
 * Renders every toast: stacked at a screen corner (user setting), newest nearest the edge, at most four at once with the older
 * ones folded into "N earlier". Hovering or focusing the stack, or hiding the tab, pauses every timer. Esc closes the focused
 * toast and Alt+T moves focus into the stack. Mounted once in the root layout; hidden when printing.
 */
export function Toaster() {
  const items = useToasts();
  const prefs = useToastPrefs();
  const router = useRouter();
  const root = useRef<HTMLDivElement>(null);
  const [expanded, setExpanded] = useState(false);
  const paused = useToastsPaused();

  useEffect(() => { loadStoredToastPrefs(); }, []);

  useEffect(() => {
    const go = (e: Event) => router.push((e as CustomEvent<string>).detail);
    const visibility = () => toastHold("hidden", document.hidden);
    const keys = (e: globalThis.KeyboardEvent) => {
      if (e.altKey && e.code === "KeyT") root.current?.querySelector<HTMLElement>("button")?.focus();
    };
    window.addEventListener(NAVIGATE_EVENT, go);
    document.addEventListener("visibilitychange", visibility);
    document.addEventListener("keydown", keys);
    visibility();
    return () => {
      window.removeEventListener(NAVIGATE_EVENT, go);
      document.removeEventListener("visibilitychange", visibility);
      document.removeEventListener("keydown", keys);
    };
  }, [router]);

  // A card that re-renders or goes away under a still cursor never gets its pointerleave (or blur), and the hold would keep every timer frozen for good (a toast
  // that never leaves). While paused, check once a second that the pointer is really over the stack and focus really inside it, and let go of what is not true.
  useEffect(() => {
    if (!paused) return;
    const id = window.setInterval(() => {
      const el = root.current;
      if (!el || !el.matches(":hover")) toastHold("pointer", false);
      if (!el || !el.contains(document.activeElement)) toastHold("focus", false);
      toastHold("hidden", document.hidden);
    }, 1000);
    return () => window.clearInterval(id);
  }, [paused]);

  if (items.length === 0) return null;
  const top = prefs.position.startsWith("top");
  const folded = !expanded && items.length > MAX_VISIBLE ? items.length - MAX_VISIBLE : 0;
  const shown = items.slice(folded);
  // Newest sits nearest the screen edge: last in the column at the bottom, first at the top.
  const ordered = top ? [...shown].reverse() : shown;

  const overflow = (items.length > MAX_VISIBLE || expanded) && (
    <div key="overflow" className="pointer-events-auto flex items-center gap-1 rounded-full border border-[var(--border)] bg-[var(--panel)] px-1 text-[12px] shadow-[var(--shadow-menu)]">
      {items.length > MAX_VISIBLE && (
        <Button size="sm" variant="ghost" aria-expanded={expanded} onClick={() => setExpanded((v) => !v)}>
          {expanded ? "Show fewer" : `${folded} earlier`}
        </Button>
      )}
      <Button size="sm" variant="ghost" onClick={() => { toast.dismiss(); setExpanded(false); }}>Clear all</Button>
    </div>
  );

  return (
    <div ref={root} data-toaster role="region" aria-label="Notifications (Alt+T to focus)"
      onPointerEnter={() => toastHold("pointer", true)} onPointerLeave={() => toastHold("pointer", false)}
      onFocus={() => toastHold("focus", true)} onBlur={(e) => { if (!e.currentTarget.contains(e.relatedTarget)) toastHold("focus", false); }}
      style={{ ["--ls-toast-from" as string]: top ? "-8px" : "8px" }}
      className={cx("pointer-events-none fixed z-[90] flex max-h-screen flex-col gap-2 overflow-y-auto p-3", PLACE[prefs.position])}>
      {top ? <>{ordered.map((t) => <ToastCard key={t.id} item={t} paused={paused} />)}{overflow}</> : <>{overflow}{ordered.map((t) => <ToastCard key={t.id} item={t} paused={paused} />)}</>}
    </div>
  );
}
