// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import { ArrowUpRight } from "lucide-react";
import { ForewardenWordmark } from "./ForewardenMark";
import { NAV_LINKS } from "./content";

const MENU_ID = "fw-menu";

/**
 * Floating glass pill that sticks to the top of the page. From md the links sit in the pill; below that a menu button opens them as a list under it.
 * The menu closes on Escape (focus returns to the button), on a link press and when the screen grows past md. `data-stuck` brightens the pill's edge
 * once the page has scrolled; it is set by an IntersectionObserver on a sentinel, not by a scroll listener.
 */
export default function SiteNav() {
  const [open, setOpen] = useState(false);
  const [stuck, setStuck] = useState(false);
  const button = useRef<HTMLButtonElement>(null);
  const sentinel = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const el = sentinel.current;
    if (!el || typeof IntersectionObserver === "undefined") return;
    const io = new IntersectionObserver(([entry]) => setStuck(!entry.isIntersecting));
    io.observe(el);
    return () => io.disconnect();
  }, []);

  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "Escape") return;
      setOpen(false);
      button.current?.focus();
    };
    const wide = matchMedia("(min-width: 768px)");
    const onWide = () => { if (wide.matches) setOpen(false); };
    document.addEventListener("keydown", onKey);
    wide.addEventListener("change", onWide);
    return () => {
      document.removeEventListener("keydown", onKey);
      wide.removeEventListener("change", onWide);
    };
  }, [open]);

  const close = () => setOpen(false);

  return (
    <>
      <div ref={sentinel} aria-hidden className="pointer-events-none absolute left-0 top-0 h-6 w-px" />
      <header className="fw-nav-shell">
        <nav aria-label="Main" className="fw-nav" data-stuck={stuck}>
          <div className="flex items-center justify-between gap-3 py-2 pl-5 pr-2">
            <Link href="/forewarden" className="rounded-full py-1">
              <ForewardenWordmark product />
            </Link>
            <ul className="hidden items-center gap-1 md:flex">
              {NAV_LINKS.map((l) => (
                <li key={l.href}><a href={l.href} className="fw-nav-link">{l.label}</a></li>
              ))}
            </ul>
            <div className="flex items-center gap-1">
              <Link href="/login" className="fw-nav-link hidden md:inline-flex">Sign in</Link>
              <a href="#request-access" className="fw-btn fw-btn-sm ls-primary hidden sm:inline-flex">
                Request access
                <span className="fw-btn-icon"><ArrowUpRight size={16} strokeWidth={1.75} aria-hidden /></span>
              </a>
              <button ref={button} type="button" className="fw-burger md:hidden" aria-expanded={open} aria-controls={MENU_ID} onClick={() => setOpen((v) => !v)}>
                <span aria-hidden />
                <span aria-hidden />
                <span className="sr-only">{open ? "Close menu" : "Open menu"}</span>
              </button>
            </div>
          </div>
          <div id={MENU_ID} className="fw-menu md:hidden" data-open={open}>
            <div>
              <ul className="flex flex-col gap-1 px-3 pb-3 pt-1">
                {NAV_LINKS.map((l) => (
                  <li key={l.href} className="fw-menu-item"><a href={l.href} onClick={close} className="flex min-h-12 items-center rounded-2xl px-4 text-[17px] text-[var(--text)] hover:bg-[var(--hover)]">{l.label}</a></li>
                ))}
                <li className="fw-menu-item"><a href="#request-access" onClick={close} className="flex min-h-12 items-center rounded-2xl px-4 text-[17px] text-[var(--text)] hover:bg-[var(--hover)] sm:hidden">Request access</a></li>
                <li className="fw-menu-item"><Link href="/login" className="flex min-h-12 items-center rounded-2xl px-4 text-[17px] text-[var(--text)] hover:bg-[var(--hover)]">Sign in</Link></li>
              </ul>
            </div>
          </div>
        </nav>
      </header>
    </>
  );
}
