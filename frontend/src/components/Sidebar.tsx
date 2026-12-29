// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { ChevronDown } from "lucide-react";
import { NAV, activeHref } from "./nav";
import { NewMenu } from "./shell/NewMenu";
import { IconTile, hueColor, type Hue } from "./shell/IconTile";
import { useFoldedSections } from "./shell/navState";
import { cx } from "./shell/cx";
import { AboutFooter } from "./about/AboutDialog";

/** Hue of every section's icons. The first section mixes hues per item (see ITEM_HUE) because it holds the most unrelated destinations. */
const SECTION_HUE: Record<string, Hue> = { main: "blue", sql: "cyan", "data-engineering": "emerald", "ai-ml": "violet", platform: "amber" };
const ITEM_HUE: Record<string, Hue> = {
  "/": "blue", "/get-started": "violet", "/learn": "amber", "/workspace": "violet", "/recents": "cyan", "/catalog": "emerald",
  "/jobs": "rose", "/compute": "blue", "/discover": "amber", "/marketplace": "violet",
};

/** 216px sidebar: New button, then the sections from nav.ts. Section headers fold; the folded state is remembered. */
export default function Sidebar() {
  const path = usePathname();
  const active = activeHref(path);
  const [folded, toggle] = useFoldedSections();

  return (
    <nav aria-label="Main" className="flex h-full w-[216px] shrink-0 flex-col overflow-y-auto overflow-x-hidden bg-[var(--shell)] px-3 pb-3">
      <div className="mb-2 shrink-0 pt-1"><NewMenu /></div>
      {NAV.map((s) => {
        const isFolded = !!s.title && folded.has(s.id);
        return (
          <div key={s.id} className="shrink-0">
            {s.title && (
              <button type="button" onClick={() => toggle(s.id)} aria-expanded={!isFolded}
                className="group mt-4 flex h-7 w-full cursor-pointer items-center gap-2 rounded-md px-2 text-left text-[11px] font-semibold uppercase leading-4 tracking-[0.08em] text-[var(--muted)] hover:bg-[var(--hover)] hover:text-[var(--text)]">
                <span aria-hidden className="size-1.5 shrink-0 rounded-full" style={{ background: hueColor(SECTION_HUE[s.id] ?? "blue"), boxShadow: `0 0 8px ${hueColor(SECTION_HUE[s.id] ?? "blue")}` }} />
                <span style={{ color: hueColor(SECTION_HUE[s.id] ?? "blue") }}>{s.title}</span>
                <ChevronDown size={14} className={cx("ml-auto opacity-0 transition-transform group-hover:opacity-100 group-focus-visible:opacity-100", isFolded && "-rotate-90 opacity-100")} />
              </button>
            )}
            {!isFolded && (
              <div className={cx("flex flex-col gap-px", s.title ? "py-px" : "pt-1")}>
                {s.items.map((it) => {
                  const on = it.href === active;
                  const hue = ITEM_HUE[it.href] ?? SECTION_HUE[s.id] ?? "blue";
                  return (
                    <Link key={it.href} href={it.href} data-tour={`nav:${it.href}`} aria-current={on ? "page" : undefined}
                      className={cx("group/nav relative flex h-7 items-center gap-2.5 rounded-md px-2 text-[13px] leading-4 hover:bg-[var(--hover)]",
                        on ? "bg-[var(--nav-active)] font-medium text-[var(--text)] before:absolute before:-left-3 before:top-1.5 before:h-4 before:w-[3px] before:rounded-r-full before:bg-[image:var(--grad-primary)] before:shadow-[0_0_10px_var(--accent)]"
                          : "text-[var(--muted)] hover:text-[var(--text)]")}>
                      <IconTile size="xs" hue={hue} glow={on} icon={<it.icon strokeWidth={1.9} />} className={cx(!on && "opacity-90 group-hover/nav:opacity-100")} />
                      <span className="truncate">{it.label}</span>
                    </Link>
                  );
                })}
              </div>
            )}
          </div>
        );
      })}
      <AboutFooter />
    </nav>
  );
}
