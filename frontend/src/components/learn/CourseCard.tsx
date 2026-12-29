// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import type { CSSProperties } from "react";
import { Badge, Skeleton, hueColor, hueLine } from "@/components/shell";
import { COVER_HUE, Cover, ProgressRing, stepNoun } from "./ui";
import type { CourseSummary } from "./types";

/** Where a course opens: a demo its landing page, everything else the lesson the learner is up to. */
export const courseHref = (course: CourseSummary) => (course.kind === "demo" ? `/learn/${course.slug}` : `/learn/${course.slug}/${course.start_lesson}`);

/** Card of the Learn grid: cover, category, title, a one line size and a progress ring. Demos open their landing page, everything else its next lesson. */
export default function CourseCard({ course }: { course: CourseSummary }) {
  const href = courseHref(course);
  const noun = stepNoun(course.kind);
  const hue = COVER_HUE[course.color];
  return (
    <Link href={href} style={{ "--card-line": hueLine(hue) } as CSSProperties}
      className="group flex flex-col gap-3 rounded-xl border border-[var(--line)] bg-[var(--surface-1)] p-3 shadow-[var(--shadow-card)] transition-[transform,border-color,background-color] hover:-translate-y-0.5 hover:border-[var(--card-line)] hover:bg-[var(--surface-2)]">
      <Cover color={course.color} icon={course.icon} className="h-28" />
      <div className="flex min-h-[64px] items-start gap-2 px-1 pb-1">
        <div className="min-w-0 flex-1">
          <div className="flex items-center gap-1.5 text-[12px] leading-4 text-[var(--muted)]">
            <span aria-hidden className="size-1.5 rounded-full" style={{ background: hueColor(hue), boxShadow: `0 0 8px ${hueColor(hue)}` }} />
            <span className="truncate">{course.category}</span>
          </div>
          <h4 className="mt-1 line-clamp-2 text-[13px] font-semibold leading-5 group-hover:text-[var(--accent-text)]">{course.title}</h4>
          <div className="mt-1 flex flex-wrap items-center gap-x-1.5 gap-y-1 text-[12px] leading-4 text-[var(--muted)]">
            {course.lesson_count} {course.lesson_count === 1 ? noun : `${noun}s`}<span aria-hidden>&middot;</span>{course.minutes} min
            {course.percent === 100 && <Badge tone="ok" className="ml-1">Completed</Badge>}
          </div>
        </div>
        <ProgressRing percent={course.percent} />
      </div>
    </Link>
  );
}

/** Placeholder with the shape of a course card while the catalog loads. */
export function CourseCardSkeleton() {
  return (
    <div className="flex flex-col gap-3 rounded-xl border border-[var(--line)] bg-[var(--surface-1)] p-3" aria-hidden>
      <Skeleton className="h-28 w-full rounded-lg" />
      <div className="flex items-start gap-2 px-1 pb-1">
        <div className="flex flex-1 flex-col gap-2">
          <Skeleton className="h-3 w-24" />
          <Skeleton className="h-4 w-4/5" />
          <Skeleton className="h-3 w-28" />
        </div>
        <Skeleton className="size-[38px] rounded-full" />
      </div>
    </div>
  );
}
