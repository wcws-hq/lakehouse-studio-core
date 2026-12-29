// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useCallback, useEffect, useId, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { usePathname, useRouter } from "next/navigation";
import { ArrowLeft, ArrowRight, Check } from "lucide-react";
import { Button } from "@/components/shell/Button";
import { joinDialogStack } from "@/components/shell/Dialog";
import { cx } from "@/components/shell/cx";
import { useReducedMotion } from "@/components/auth/useReducedMotion";
import { endTour, stepTour, useActiveTour, type CoachStop } from "./tourStore";

const PAD = 6;
const MARGIN = 12;
const GAP = 14;
const FIND_FOR_MS = 1800;
const NARROW = 640;

/** The element a stop points at, when it is on screen and has a size. */
function findTarget(name: string): HTMLElement | null {
  const el = document.querySelector<HTMLElement>(`[data-tour="${CSS.escape(name)}"]`);
  if (!el || el.closest("[inert], [hidden]")) return null;
  const r = el.getBoundingClientRect();
  return r.width > 0 && r.height > 0 ? el : null;
}

const FOCUSABLE = "a[href], button:not([disabled]), input:not([disabled]), textarea:not([disabled]), select:not([disabled]), [tabindex]:not([tabindex='-1'])";

type Where = { x: number; y: number; w: number; h: number };

/** Puts the card beside the target (right, left, below, above in that order) and keeps it fully on screen. Narrow screens dock it to the bottom or top edge. */
function place(card: HTMLElement, r: DOMRect): void {
  const vw = window.innerWidth;
  const vh = window.innerHeight;
  if (vw < NARROW) {
    const top = r.top + r.height / 2 > vh / 2;
    card.style.left = `${MARGIN}px`;
    card.style.width = `${vw - MARGIN * 2}px`;
    card.style.top = top ? `${MARGIN}px` : "auto";
    card.style.bottom = top ? "auto" : `${MARGIN}px`;
    return;
  }
  const w = Math.min(340, vw - MARGIN * 2);
  card.style.width = `${w}px`;
  const h = card.offsetHeight;
  const spots: Where[] = [
    { x: r.right + PAD + GAP, y: r.top + r.height / 2 - h / 2, w, h },
    { x: r.left - PAD - GAP - w, y: r.top + r.height / 2 - h / 2, w, h },
    { x: r.left + r.width / 2 - w / 2, y: r.bottom + PAD + GAP, w, h },
    { x: r.left + r.width / 2 - w / 2, y: r.top - PAD - GAP - h, w, h },
  ];
  const fits = (s: Where) => s.x >= MARGIN && s.y >= MARGIN && s.x + s.w <= vw - MARGIN && s.y + s.h <= vh - MARGIN;
  const spot = spots.find(fits) ?? spots[2];
  card.style.bottom = "auto";
  card.style.left = `${Math.max(MARGIN, Math.min(spot.x, vw - w - MARGIN))}px`;
  card.style.top = `${Math.max(MARGIN, Math.min(spot.y, vh - h - MARGIN))}px`;
}

/**
 * The card of one stop. `found` is the element it points at; without one the card sits in the middle of the screen.
 * Keyboard: Right arrow and Enter on Next go forward, Left arrow goes back, Escape closes, Tab stays inside the card.
 */
function StopLayer({ stop, index, total, found, last }: { stop: CoachStop; index: number; total: number; found: HTMLElement | null; last: boolean }) {
  const reduced = useReducedMotion();
  const titleId = useId();
  const bodyId = useId();
  const card = useRef<HTMLDivElement>(null);
  const spot = useRef<HTMLDivElement>(null);
  const opener = useRef<HTMLElement | null>(typeof document === "undefined" ? null : (document.activeElement as HTMLElement | null));

  // Keep the spotlight and the card on the target while the page scrolls, resizes or reflows.
  useEffect(() => {
    if (!found) return;
    const el = found;
    let frame = 0;
    const move = () => {
      frame = 0;
      const r = el.getBoundingClientRect();
      const s = spot.current;
      if (s) {
        s.style.left = `${r.left - PAD}px`;
        s.style.top = `${r.top - PAD}px`;
        s.style.width = `${r.width + PAD * 2}px`;
        s.style.height = `${r.height + PAD * 2}px`;
      }
      if (card.current) place(card.current, r);
    };
    const queue = () => { if (!frame) frame = requestAnimationFrame(move); };
    el.scrollIntoView({ block: "nearest", inline: "nearest", behavior: reduced ? "auto" : "smooth" }); // no movement when it is already on screen
    move();
    window.addEventListener("resize", queue);
    window.addEventListener("scroll", queue, true);
    const ro = new ResizeObserver(queue);
    ro.observe(el);
    if (card.current) ro.observe(card.current);
    return () => {
      if (frame) cancelAnimationFrame(frame);
      window.removeEventListener("resize", queue);
      window.removeEventListener("scroll", queue, true);
      ro.disconnect();
    };
  }, [found, reduced]);

  // Focus moves to the card, stays inside it, and returns to where it was when the tour ends.
  useEffect(() => {
    const el = card.current;
    if (!el) return;
    const leave = joinDialogStack(el);
    el.querySelector<HTMLElement>("[data-autofocus]")?.focus();
    const key = (e: KeyboardEvent) => {
      if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); endTour("skip"); return; }
      if (e.key === "ArrowRight" && !e.defaultPrevented) { e.preventDefault(); stepTour(1); return; }
      if (e.key === "ArrowLeft" && !e.defaultPrevented) { e.preventDefault(); stepTour(-1); return; }
      if (e.key !== "Tab") return;
      const f = [...el.querySelectorAll<HTMLElement>(FOCUSABLE)];
      if (f.length === 0) return;
      const i = f.indexOf(document.activeElement as HTMLElement);
      if (e.shiftKey && i <= 0) { e.preventDefault(); f[f.length - 1].focus(); }
      else if (!e.shiftKey && (i < 0 || i === f.length - 1)) { e.preventDefault(); f[0].focus(); }
    };
    document.addEventListener("keydown", key, true);
    const from = opener.current;
    return () => { document.removeEventListener("keydown", key, true); leave(); from?.focus?.(); };
  }, []);

  const centered = !found;
  const body = (
    <div ref={card} role="dialog" aria-modal="true" aria-labelledby={titleId} aria-describedby={bodyId} tabIndex={-1}
      className={cx("z-[82] rounded-xl border border-[var(--line-strong)] bg-[var(--panel)] p-4 text-[13px] leading-5 text-[var(--text)] shadow-[var(--shadow-menu)] outline-none",
        centered ? "w-[min(380px,calc(100vw-24px))]" : "fixed", !reduced && "ls-pop")} data-coach-card>
      {total > 1 && (
        <div className="mb-2 flex items-center gap-1.5" aria-hidden>
          {Array.from({ length: total }, (_, i) => (
            <span key={i} className={cx("h-1 rounded-full transition-[width,background-color]", i === index ? "w-5 bg-[var(--accent)]" : i < index ? "w-2 bg-[var(--accent-line)]" : "w-2 bg-[var(--line-strong)]")} />
          ))}
          <span className="ml-auto text-[12px] text-[var(--muted)]">{index + 1} of {total}</span>
        </div>
      )}
      <h2 id={titleId} className="text-[15px] font-semibold leading-6 tracking-tight">{stop.title}</h2>
      <p id={bodyId} className="mt-1 text-[var(--muted)]">{stop.body}</p>
      {centered && stop.target && (
        <p className="mt-2 rounded-md bg-[var(--surface-3)] px-2.5 py-1.5 text-[12px] text-[var(--muted)]">This part of the screen is not visible right now, so here is a description instead. On a narrow window it may be inside the menu at the top left.</p>
      )}
      <div className="mt-3.5 flex flex-wrap items-center gap-2">
        <Button size="sm" variant="ghost" onClick={() => endTour("skip")} className="-ml-2.5 text-[var(--muted)]">Skip tour</Button>
        <span className="ml-auto flex gap-2">
          {index > 0 && <Button size="sm" icon={<ArrowLeft />} onClick={() => stepTour(-1)}>Back</Button>}
          <Button size="sm" variant="primary" data-autofocus iconRight={last ? <Check /> : <ArrowRight />} onClick={() => stepTour(1)}>{last ? "Done" : "Next"}</Button>
        </span>
      </div>
    </div>
  );

  return (
    <>
      {found && (
        <div ref={spot} aria-hidden
          className={cx("pointer-events-none fixed z-[81] rounded-[10px] outline outline-2 outline-[var(--accent)] shadow-[0_0_0_100vmax_var(--overlay)]", !reduced && "transition-[left,top,width,height] duration-200")} />
      )}
      {centered ? <div className="fixed inset-0 z-[81] bg-[var(--overlay)]" aria-hidden /> : null}
      {centered ? <div className="fixed inset-0 z-[82] flex items-center justify-center p-3">{body}</div> : body}
    </>
  );
}

/** Looks for the stop's target for a short while (the page may still be loading after a route change), then gives up and falls back to the centered card. */
function Stop({ stop, index, total }: { stop: CoachStop; index: number; total: number }) {
  const [found, setFound] = useState<HTMLElement | null>(null);
  const [settled, setSettled] = useState(!stop.target);
  const path = usePathname();
  const router = useRouter();
  const onRoute = !stop.route || path === stop.route || (stop.route !== "/get-started" && path.startsWith(`${stop.route}/`)); // the guide's own stops live on its overview, not on a step page under it

  useEffect(() => {
    if (!onRoute && stop.route) router.push(stop.route);
  }, [onRoute, stop.route, router]);

  useEffect(() => {
    const name = stop.target;
    if (!name || !onRoute) return;
    const started = Date.now();
    const look = () => {
      const el = findTarget(name);
      if (el) { setFound(el); setSettled(true); return true; }
      if (Date.now() - started > FIND_FOR_MS) { setFound(null); setSettled(true); return true; }
      return false;
    };
    if (look()) return;
    const timer = window.setInterval(() => { if (look()) clearInterval(timer); }, 100);
    return () => clearInterval(timer);
  }, [stop.target, onRoute, path]);

  const ready = settled && onRoute;
  return (
    <>
      <div role="status" aria-live="polite" className="sr-only">{`Step ${index + 1} of ${total}: ${stop.title}`}</div>
      {ready ? <StopLayer key={stop.id} stop={stop} index={index} total={total} found={found} last={index === total - 1} /> : null}
    </>
  );
}

/**
 * The tour overlay, mounted once in the app shell. It is idle until `startTour` is called. A transparent layer keeps clicks off the page behind
 * the spotlight while a tour is open, and every part of it respects reduced motion.
 */
export function Coachmarks() {
  const tour = useActiveTour();
  const mounted = typeof document !== "undefined";
  const stop = tour?.stops[tour.index];
  const swallow = useCallback((e: { preventDefault: () => void; stopPropagation: () => void }) => { e.preventDefault(); e.stopPropagation(); }, []);
  if (!mounted || !tour || !stop) return null;
  return createPortal(
    <div data-coach-root>
      <div aria-hidden className="fixed inset-0 z-[80]" onMouseDown={swallow} onClick={swallow} />
      <Stop key={`${tour.id}:${stop.id}:${tour.index}`} stop={stop} index={tour.index} total={tour.stops.length} />
    </div>,
    document.body,
  );
}
