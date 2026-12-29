// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { ArrowLeft } from "lucide-react";
import { useId } from "react";
import { Button, EmptyState, Page, cx, hueBg, hueColor, hueLine, toast, type Hue } from "@/components/shell";
import { COURSE_ICON } from "./icons";
import type { Color, CourseIconKey, Kind, NewAchievement } from "./types";

/** "step" for demos and tours, "lesson" for everything else. */
export const stepNoun = (kind: Kind) => (kind === "demo" || kind === "tour" ? "step" : "lesson");

/** The design system hue behind each cover color of course.yaml. */
export const COVER_HUE: Record<Color, Hue> = { purple: "violet", pink: "rose", blue: "blue", green: "emerald", orange: "amber", teal: "cyan" };

/** Cover art of a course card: a hue aurora over a recessed surface, an oversized watermark icon and a glowing icon tile. Decorative. */
export function Cover({ color, icon, className, tile = 48 }: { color: Color; icon: CourseIconKey; className?: string; tile?: number }) {
  const hue = COVER_HUE[color];
  const Icon = COURSE_ICON[icon];
  return (
    <div aria-hidden className={cx("relative flex items-center justify-center overflow-hidden rounded-lg", className)}
      style={{
        background: `radial-gradient(120% 140% at 12% 0%, ${hueBg(hue)}, transparent 62%), radial-gradient(90% 110% at 100% 100%, ${hueBg(hue)}, transparent 70%), var(--surface-1)`,
        boxShadow: `inset 0 0 0 1px ${hueLine(hue)}`,
      }}>
      <Icon className="absolute -right-2 -top-3" size={Math.round(tile * 2.4)} strokeWidth={1} style={{ color: hueColor(hue), opacity: 0.12 }} />
      <span className="relative grid place-items-center rounded-xl"
        style={{ width: tile, height: tile, color: hueColor(hue), background: hueBg(hue), boxShadow: `inset 0 0 0 1px ${hueLine(hue)}, 0 0 32px -6px ${hueColor(hue)}` }}>
        <Icon size={Math.round(tile / 2)} strokeWidth={1.7} />
      </span>
    </div>
  );
}

/** Round progress with the percentage inside. */
export function ProgressRing({ percent, size = 38 }: { percent: number; size?: number }) {
  const gradient = useId();
  const stroke = 3.5;
  const r = (size - stroke) / 2;
  const circ = 2 * Math.PI * r;
  return (
    <span className="relative inline-grid shrink-0 place-items-center" style={{ width: size, height: size }} role="img" aria-label={`${percent}% complete`}>
      <svg width={size} height={size} className="-rotate-90" aria-hidden>
        <defs>
          <linearGradient id={gradient} x1="0" y1="0" x2="1" y2="1">
            <stop offset="0" style={{ stopColor: "var(--accent-4)" }} />
            <stop offset="1" style={{ stopColor: "var(--accent-3)" }} />
          </linearGradient>
        </defs>
        <circle cx={size / 2} cy={size / 2} r={r} fill="none" stroke="var(--line-strong)" strokeWidth={stroke} />
        <circle cx={size / 2} cy={size / 2} r={r} fill="none" stroke={`url(#${gradient})`} strokeWidth={stroke} strokeLinecap="round"
          strokeDasharray={circ} strokeDashoffset={circ * (1 - Math.min(100, percent) / 100)} className="transition-[stroke-dashoffset] duration-500" />
      </svg>
      <span className="absolute text-[10px] font-semibold leading-none tabular-nums text-[var(--text)]">{percent}%</span>
    </span>
  );
}

/** Slim progress bar, 6px high. */
export function ProgressBar({ value, max, label }: { value: number; max: number; label?: string }) {
  const pct = max > 0 ? Math.min(100, Math.round((value / max) * 100)) : 0;
  return (
    <div className="h-1.5 w-full overflow-hidden rounded-full bg-[var(--surface-4)]" role="progressbar" aria-valuenow={value} aria-valuemin={0} aria-valuemax={max} aria-label={label}>
      <div className="h-full rounded-full bg-[image:linear-gradient(90deg,var(--accent-4),var(--accent-3))] shadow-[0_0_8px_var(--accent-4)] transition-[width] duration-500" style={{ width: `${pct}%` }} />
    </div>
  );
}

const WHEN = new Intl.DateTimeFormat("en-US", { month: "short", day: "numeric", year: "numeric" });
export const when = (iso: string) => WHEN.format(new Date(iso));

/** One toast per achievement the server reports as newly unlocked. */
export function announceAchievements(fresh: NewAchievement[]) {
  for (const a of fresh) toast.success(`Achievement unlocked: ${a.title}`, { id: `achievement:${a.id}`, key: `achievement:${a.id}`, description: a.description, duration: 9000 });
}

/** What a course or lesson page shows when it cannot be opened: an unknown address (404) or a server failure. */
export function LearnError({ what, notFound, message }: { what: "course" | "lesson"; notFound: boolean; message: string }) {
  return (
    <Page maxWidth={720}>
      <EmptyState art="search" className="py-24"
        title={notFound ? `This ${what} does not exist` : `This ${what} could not be opened`}
        description={notFound ? "The address may be mistyped, or the content was renamed." : message}
        action={<Button variant="primary" href="/learn" icon={<ArrowLeft />}>Back to Learn</Button>} />
    </Page>
  );
}
