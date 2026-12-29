// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { BookOpen, ChevronRight, CirclePlay, GraduationCap, Map as MapIcon, Sparkles, Trophy } from "lucide-react";
import { useEffect, useMemo, useState, type ReactNode } from "react";
import { Badge, Button, EmptyState, IconTile, Page, PageHeader, SearchInput, Skeleton, Tabs, type Hue } from "@/components/shell";
import { ErrorBanner } from "@/components/workspace/ui";
import CourseCard, { CourseCardSkeleton, courseHref } from "./CourseCard";
import { SendFeedback } from "./Feedback";
import type { CourseSummary, Kind, Overview } from "./types";
import { ProgressRing, announceAchievements } from "./ui";
import { useLearn } from "./useLearn";

type Tab = "all" | Kind;

/** Sections in page order, with the tab that shows only that kind. */
const SECTIONS: { kind: Kind; tab: string; title: string; hue: Hue; icon: ReactNode }[] = [
  { kind: "course", tab: "Courses", title: "Take a course", hue: "blue", icon: <BookOpen /> },
  { kind: "demo", tab: "Demos", title: "Explore interactive demos", hue: "violet", icon: <CirclePlay /> },
  { kind: "tour", tab: "Product tours", title: "Product tours", hue: "cyan", icon: <MapIcon /> },
  { kind: "tutorial", tab: "Interactive learning", title: "Interactive learning", hue: "amber", icon: <Sparkles /> },
];

/** Cards shown before "See more". */
const FIRST_PAGE = 12;

function Section({ title, icon, hue, courses }: { title: string; icon: ReactNode; hue: Hue; courses: CourseSummary[] }) {
  const [all, setAll] = useState(false);
  const shown = all ? courses : courses.slice(0, FIRST_PAGE);
  return (
    <section className="mt-8" aria-label={title}>
      <div className="mb-4 flex items-center gap-2.5">
        <IconTile icon={icon} hue={hue} size="md" />
        <h3 className="text-[16px] font-semibold leading-6">{title}</h3>
        <Badge>{courses.length}</Badge>
      </div>
      <div className="grid grid-cols-[repeat(auto-fill,minmax(250px,1fr))] gap-4">{shown.map((c) => <CourseCard key={c.slug} course={c} />)}</div>
      {courses.length > FIRST_PAGE && (
        <div className="mt-4 flex justify-center">
          <Button onClick={() => setAll((v) => !v)}>{all ? "See less" : "See more"}</Button>
        </div>
      )}
    </section>
  );
}

/** Where the learner stands across every course, and the one click to carry on. */
function ProgressBanner({ courses }: { courses: CourseSummary[] }) {
  const total = courses.reduce((n, c) => n + c.lesson_count, 0);
  const done = courses.reduce((n, c) => n + c.completed_count, 0);
  const finished = courses.filter((c) => c.completed_count === c.lesson_count).length;
  const current = courses.find((c) => c.completed_count > 0 && c.completed_count < c.lesson_count);
  const first = courses.find((c) => c.kind === "course" && c.completed_count === 0);
  const next = current ?? first;
  return (
    <div className="mt-2 flex flex-wrap items-center gap-x-5 gap-y-3 rounded-xl border border-[var(--line)] bg-[var(--surface-1)] p-4 shadow-[var(--shadow-card)]
      [background-image:radial-gradient(600px_160px_at_0%_0%,var(--accent-4-bg),transparent_70%)]">
      <ProgressRing percent={total ? Math.round((100 * done) / total) : 0} size={56} />
      <div className="min-w-[200px] flex-1">
        <div className="text-[15px] font-semibold leading-6">{done} of {total} lessons and steps complete</div>
        <div className="text-[var(--muted)]">{finished} of {courses.length} finished. {done === 0 ? "Pick anything below to begin." : "Your progress is saved as you go."}</div>
      </div>
      {next && (
        <Button variant="primary" href={courseHref(next)} iconRight={<ChevronRight />} className="max-w-full">
          <span className="truncate">{current ? `Continue ${next.title}` : `Start ${next.title}`}</span>
        </Button>
      )}
    </div>
  );
}

export default function LearnHome() {
  const { data, error } = useLearn<Overview>("/api/learn");
  const [q, setQ] = useState("");
  const [tab, setTab] = useState<Tab>("all");

  useEffect(() => {
    if (data) announceAchievements(data.new_achievements);
  }, [data]);

  const needle = q.trim().toLowerCase();
  const matching = useMemo(
    () => (data?.courses ?? []).filter((c) => !needle || [c.title, c.summary, c.category].some((t) => t.toLowerCase().includes(needle))),
    [data, needle],
  );
  const shown = SECTIONS.filter((s) => tab === "all" || tab === s.kind).map((s) => ({ ...s, courses: matching.filter((c) => c.kind === s.kind) })).filter((s) => s.courses.length > 0);
  const tabs = [
    { value: "all" as Tab, label: "All", count: data?.courses.length },
    ...SECTIONS.map((s) => ({ value: s.kind as Tab, label: s.tab, count: data?.courses.filter((c) => c.kind === s.kind).length })),
  ];

  return (
    <Page maxWidth={1200} className="px-6 py-6">
      <PageHeader icon={<GraduationCap />} iconHue="amber" title="Learn"
        description="Short hands-on courses, guided demos and product tours that run on the sample warehouse."
        actions={<><SendFeedback page="learn" /><Button href="/learn/achievements" icon={<Trophy />} iconRight={<ChevronRight />}>Achievements</Button></>}
        tabs={<Tabs<Tab> className="max-md:flex-wrap max-md:gap-y-2" tabs={tabs} value={tab} onChange={setTab} trailing={<SearchInput value={q} onValueChange={setQ} placeholder="Search" aria-label="Search Learn" />} />} />

      {error && <ErrorBanner message={error} />}
      {!data && !error && (
        <div role="status" aria-label="Loading" className="mt-6">
          <Skeleton className="mb-8 h-[88px] w-full rounded-xl" />
          <div className="grid grid-cols-[repeat(auto-fill,minmax(250px,1fr))] gap-4">{Array.from({ length: 8 }, (_, i) => <CourseCardSkeleton key={i} />)}</div>
        </div>
      )}

      {data && !needle && <ProgressBanner courses={data.courses} />}
      {data && shown.length === 0 && (needle
        ? <EmptyState art="search" title="No matches" description={`Nothing in Learn matches "${q.trim()}".`} action={<Button onClick={() => setQ("")}>Clear search</Button>} />
        : <EmptyState art="list" title="Nothing to learn here yet" description="No content of this kind has been added to this workspace." />)}
      {data && shown.map((s) => <Section key={s.kind} title={s.title} icon={s.icon} hue={s.hue} courses={s.courses} />)}
    </Page>
  );
}
