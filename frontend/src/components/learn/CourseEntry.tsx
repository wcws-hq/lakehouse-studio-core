// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { CircleCheck, Clock, Play } from "lucide-react";
import { useRouter } from "next/navigation";
import { useEffect } from "react";
import { Badge, Button, Page, PageHeader, Skeleton, hueColor, hueLine } from "@/components/shell";
import { Helpful } from "./Feedback";
import { COURSE_ICON } from "./icons";
import type { CourseDetail } from "./types";
import { COVER_HUE, Cover, LearnError, ProgressBar } from "./ui";
import { useLearn } from "./useLearn";

/** Placeholder with the shape of the demo landing page. */
function EntrySkeleton() {
  return (
    <Page maxWidth={880} className="px-6 py-6">
      <div role="status" aria-label="Loading" className="flex flex-col gap-6">
        <Skeleton className="h-4 w-48" />
        <Skeleton className="h-10 w-80" />
        <Skeleton className="h-[300px] w-full rounded-xl" />
        <Skeleton className="h-4 w-full" />
        <Skeleton className="h-4 w-2/3" />
      </div>
    </Page>
  );
}

/**
 * Entry of /learn/<course>. A demo opens its landing page: scenario, what you will learn and a start button.
 * Courses, tutorials and tours have no landing page of their own, they open the lesson the learner is up to.
 */
export default function CourseEntry({ slug }: { slug: string }) {
  const { data: course, error, notFound } = useLearn<CourseDetail>(`/api/learn/courses/${encodeURIComponent(slug)}`);
  const router = useRouter();
  const redirect = course && course.kind !== "demo" ? `/learn/${course.slug}/${course.start_lesson}` : null;

  useEffect(() => {
    if (redirect) router.replace(redirect);
  }, [redirect, router]);

  if (error) return <LearnError what="course" notFound={notFound} message={error} />;
  if (!course || redirect) return <EntrySkeleton />;

  const started = course.completed_count > 0;
  const finished = course.completed_count === course.lesson_count;
  const hue = COVER_HUE[course.color];
  const Icon = COURSE_ICON[course.icon];

  return (
    <Page maxWidth={880} className="px-6 py-6">
      <PageHeader breadcrumb={[{ label: "Learn", href: "/learn" }, { label: course.title }]} icon={<Icon />} iconHue={hue} title={course.title}
        description={<span className="flex flex-wrap items-center gap-2"><Badge tone="violet">Interactive demo</Badge><Badge>{course.level}</Badge><Badge icon={<Clock />}>{course.minutes} min</Badge></span>} />

      <div className="grid overflow-hidden rounded-xl border border-[var(--line)] bg-[var(--surface-1)] shadow-[var(--shadow-card)] md:grid-cols-[1fr_300px]">
        <Cover color={course.color} icon={course.icon} tile={96} className="min-h-[200px] !rounded-none md:min-h-[320px]" />
        <div className="flex flex-col justify-center gap-3 border-t border-[var(--divider)] p-6 md:border-l md:border-t-0">
          <div className="text-[16px] font-semibold leading-6">Ready to try?</div>
          <p className="text-[var(--muted)]">
            Work through {course.lesson_count} short {course.lesson_count === 1 ? "step" : "steps"}, about {course.minutes} min in total.
            Each step runs real queries on the sample warehouse.
          </p>
          <Button variant="primary" href={`/learn/${course.slug}/${course.start_lesson}`} icon={<Play />} className="self-start">
            {finished ? "Review the demo" : started ? "Continue the demo" : "Start the demo"}
          </Button>
          {started && (
            <div>
              <div className="mb-1.5 text-[12px] leading-4 text-[var(--muted)]">{course.completed_count} of {course.lesson_count} steps complete</div>
              <ProgressBar value={course.completed_count} max={course.lesson_count} label="Demo progress" />
            </div>
          )}
        </div>
      </div>

      <h2 className="mt-8 text-[16px] font-semibold leading-6">Scenario</h2>
      <p className="mt-2 text-[var(--muted)]">{course.summary}</p>

      {course.learn.length > 0 && (
        <>
          <h2 className="mt-8 text-[16px] font-semibold leading-6">What you&apos;ll learn</h2>
          <ul className="mt-3 grid gap-2 sm:grid-cols-2">
            {course.learn.map((item) => (
              <li key={item} className="flex items-start gap-2.5 rounded-lg border border-[var(--line)] bg-[var(--surface-1)] p-3">
                <CircleCheck size={16} className="mt-0.5 shrink-0 text-[var(--ok)]" aria-hidden />{item}
              </li>
            ))}
          </ul>
        </>
      )}

      <h2 className="mt-8 text-[16px] font-semibold leading-6">The steps</h2>
      <ol className="mt-3 flex flex-col gap-2">
        {course.lessons.map((l, i) => (
          <li key={l.slug} className="flex items-center gap-3 rounded-lg border border-[var(--line)] bg-[var(--surface-1)] px-3 py-2.5">
            <span className="grid size-6 shrink-0 place-items-center rounded-full text-[12px] font-semibold"
              style={l.completed ? { background: "var(--ok-bg)", color: "var(--ok)", boxShadow: "inset 0 0 0 1px var(--accent-4-line)" } : { background: "var(--tag-bg)", color: hueColor(hue), boxShadow: `inset 0 0 0 1px ${hueLine(hue)}` }}>
              {l.completed ? <CircleCheck size={14} aria-label="Completed" /> : i + 1}
            </span>
            <span className="min-w-0 flex-1">
              <span className="block font-medium leading-5">{l.title}</span>
              <span className="block truncate text-[12px] leading-4 text-[var(--muted)]">{l.summary}</span>
            </span>
            <span className="shrink-0 text-[12px] text-[var(--muted)]">{l.minutes} min</span>
          </li>
        ))}
      </ol>

      <div className="mt-10"><Helpful target={{ page: "course", course: course.slug }} /></div>
    </Page>
  );
}
