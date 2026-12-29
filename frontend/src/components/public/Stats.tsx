// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useLayoutEffect, useRef } from "react";
import { STATS } from "./content";

const DURATION = 1400;

/** Counts a number up the first time it is on screen. The text is rendered with its final value; the animation rewrites the text node only, so nothing re-renders. */
function Count({ value }: { value: number }) {
  const ref = useRef<HTMLSpanElement>(null);

  useLayoutEffect(() => {
    const el = ref.current;
    if (!el || matchMedia("(prefers-reduced-motion: reduce)").matches || typeof IntersectionObserver === "undefined") return;
    let frame = 0;
    el.textContent = "0";
    const run = () => {
      const start = performance.now();
      const step = (now: number) => {
        const t = Math.min(1, (now - start) / DURATION);
        el.textContent = String(Math.round(value * (1 - (1 - t) ** 4)));
        if (t < 1) frame = requestAnimationFrame(step);
      };
      frame = requestAnimationFrame(step);
    };
    const io = new IntersectionObserver((entries) => {
      if (!entries.some((e) => e.isIntersecting)) return;
      io.disconnect();
      run();
    }, { threshold: 0.6 });
    io.observe(el);
    return () => {
      io.disconnect();
      cancelAnimationFrame(frame);
      el.textContent = String(value);
    };
  }, [value]);

  return (
    <>
      <span ref={ref} aria-hidden className="tnum inline-block min-w-[2ch]">{value}</span>
      <span className="sr-only">{value}</span>
    </>
  );
}

/** Four facts counted from the repository (see content.ts), set as a ruled strip rather than four boxes. */
export default function Stats() {
  return (
    <dl className="grid grid-cols-2 gap-y-10 border-y border-[var(--divider)] py-10 lg:grid-cols-4 lg:gap-y-0">
      {STATS.map((s, i) => (
        <div key={s.label} className={`flex flex-col px-1 sm:px-6 ${i > 0 ? "lg:border-l lg:border-[var(--divider)]" : "lg:pl-0"} ${i % 2 === 1 ? "max-lg:border-l max-lg:border-[var(--divider)] max-lg:pl-6" : ""}`}>
          <dd className="mono order-1 text-[44px] font-medium leading-none tracking-[-0.04em] text-[var(--text)] sm:text-[56px]"><Count value={s.value} /></dd>
          <dt className="order-2 mt-3 text-[15px] font-medium leading-snug text-[var(--text)]">{s.label}</dt>
          <dd className="order-3 mt-1.5 text-[13px] leading-snug text-[var(--muted)]">{s.detail}</dd>
        </div>
      ))}
    </dl>
  );
}
