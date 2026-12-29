// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useRef, type CSSProperties, type ElementType, type ReactNode } from "react";

/**
 * Brings its children up into place the first time they scroll into view. The markup is rendered in its final state, so without script (or with
 * reduced motion) everything is simply there. After hydration, only blocks that start below the fold are set back and then released by one
 * IntersectionObserver each; blocks already on screen never move, so the first paint does not jump and nothing shifts the layout (transform and filter only).
 */
export default function Reveal({ as, delay = 0, className, children }: { as?: ElementType; delay?: number; className?: string; children: ReactNode }) {
  const Tag = as ?? "div";
  const ref = useRef<HTMLElement>(null);

  useEffect(() => {
    const el = ref.current;
    if (!el || matchMedia("(prefers-reduced-motion: reduce)").matches || typeof IntersectionObserver === "undefined") return;
    if (el.getBoundingClientRect().top < window.innerHeight) return;
    el.dataset.state = "hidden";
    const io = new IntersectionObserver((entries) => {
      if (!entries.some((e) => e.isIntersecting)) return;
      el.dataset.state = "shown";
      io.disconnect();
    }, { rootMargin: "0px 0px -8% 0px", threshold: 0.08 });
    io.observe(el);
    return () => io.disconnect();
  }, []);

  return <Tag ref={ref} className={`fw-reveal ${className ?? ""}`} style={delay ? ({ "--fw-delay": `${delay}ms` } as CSSProperties) : undefined}>{children}</Tag>;
}
