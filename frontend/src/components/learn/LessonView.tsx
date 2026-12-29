// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { ChevronLeft, ChevronRight, CircleCheck, Clock, Flag, GraduationCap, PanelRightClose, PanelRightOpen, Trophy } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "@/app/lib";
import { Badge, Button, IconButton, IconTile, PageHeader, Skeleton, cx, toast } from "@/components/shell";
import { Helpful } from "./Feedback";
import Markdown from "./Markdown";
import Quiz from "./Quiz";
import RunnableSql from "./RunnableSql";
import SampleDataNotice from "./SampleDataNotice";
import type { CompleteResult, CourseDetail, LessonDetail, LessonItem, NewAchievement, QuizResult } from "./types";
import { LearnError, ProgressBar, announceAchievements, stepNoun, when } from "./ui";
import { useLearn } from "./useLearn";

const capitalized = (word: string) => word.charAt(0).toUpperCase() + word.slice(1);

/** What an outline entry says besides its title: length and what the lesson contains. */
const meta = (l: LessonItem) => [`${l.minutes} min`, ...(l.practice_count > 0 ? ["Practice"] : []), ...(l.question_count > 0 ? ["Quiz"] : [])];

/** Lessons grouped under their section heading. Lessons without a section share one unnamed group. */
function groups(lessons: LessonItem[]) {
  const out: { title: string; items: { lesson: LessonItem; index: number }[] }[] = [];
  lessons.forEach((lesson, index) => {
    const last = out[out.length - 1];
    if (last && last.title === lesson.section) last.items.push({ lesson, index });
    else out.push({ title: lesson.section, items: [{ lesson, index }] });
  });
  return out;
}

function Outline({ course, current, onCollapse }: { course: CourseDetail; current: string; onCollapse: () => void }) {
  return (
    <aside aria-label="Lessons in this course" className="flex w-[288px] shrink-0 flex-col border-l border-[var(--divider)] bg-[var(--surface-1)] xl:w-[320px]">
      <div className="flex items-start gap-2 border-b border-[var(--divider)] bg-[var(--raised)] py-3 pl-4 pr-2">
        <div className="min-w-0 flex-1">
          <h4 className="text-[13px] font-semibold leading-5">{course.title}</h4>
          <div className="mb-1.5 mt-0.5 text-[12px] leading-4 text-[var(--muted)]">{course.completed_count} of {course.lesson_count} complete</div>
          <ProgressBar value={course.completed_count} max={course.lesson_count} label="Course progress" />
        </div>
        <IconButton label="Collapse lesson sidebar" icon={<PanelRightClose />} onClick={onCollapse} />
      </div>
      <ul className="min-h-0 flex-1 overflow-y-auto pb-2">
        {groups(course.lessons).map((g, gi) => (
          <li key={gi} className={cx(gi > 0 && "border-t border-[var(--divider)]")}>
            {g.title && <div className="px-4 pb-1 pt-3 text-[12px] font-semibold uppercase leading-4 tracking-wide text-[var(--muted)]">{g.title}</div>}
            <ul>
              {g.items.map(({ lesson: l, index }) => {
                const active = l.slug === current;
                return (
                  <li key={l.slug}>
                    <Link href={`/learn/${course.slug}/${l.slug}`} aria-current={active ? "page" : undefined}
                      className={cx("relative flex items-start gap-3 px-4 py-2.5 leading-5 hover:bg-[var(--hover)]",
                        active && "bg-[var(--nav-active)] before:absolute before:inset-y-2 before:left-0 before:w-[3px] before:rounded-r-full before:bg-[image:var(--grad-primary)] before:shadow-[0_0_10px_var(--accent)]")}>
                      <span className={cx("mt-px grid size-5 shrink-0 place-items-center rounded-full text-[11px] font-semibold tabular-nums",
                        l.completed ? "bg-[var(--ok-bg)] text-[var(--ok)] shadow-[inset_0_0_0_1px_var(--accent-4-line)]"
                          : active ? "bg-[var(--accent-bg)] text-[var(--accent-text)] shadow-[inset_0_0_0_1px_var(--accent-line)]" : "bg-[var(--tag-bg)] text-[var(--muted)]")}>
                        {l.completed ? <CircleCheck size={13} aria-label="Completed" /> : index + 1}
                      </span>
                      <span className="min-w-0 flex-1">
                        <span className={cx("block", active && "font-semibold text-[var(--accent-text)]")}>{l.title}</span>
                        <span className="mt-0.5 block text-[12px] leading-4 text-[var(--muted)]">{meta(l).join(" \u00b7 ")}</span>
                      </span>
                    </Link>
                  </li>
                );
              })}
            </ul>
          </li>
        ))}
      </ul>
    </aside>
  );
}

/** Placeholder with the shape of the lesson outline. */
function OutlineSkeleton() {
  return (
    <aside aria-hidden className="flex w-[288px] shrink-0 flex-col gap-3 border-l border-[var(--divider)] bg-[var(--surface-1)] p-4 xl:w-[320px]">
      <Skeleton className="h-5 w-40" />
      <Skeleton className="h-1.5 w-full" />
      {Array.from({ length: 6 }, (_, i) => <Skeleton key={i} className="h-9 w-full" />)}
    </aside>
  );
}

/** Placeholder with the shape of a lesson: header, a few paragraphs, a code block and the outline. */
function LessonSkeleton() {
  return (
    <div className="flex h-full min-h-0" role="status" aria-label="Loading">
      <div className="mx-auto w-full max-w-[892px] flex-1 px-6 pt-6">
        <Skeleton className="mb-3 h-4 w-56" />
        <Skeleton className="mb-3 h-8 w-80" />
        <Skeleton className="mb-8 h-5 w-48" />
        <div className="flex flex-col gap-2.5">
          {[100, 96, 88, 100, 62].map((w, i) => <Skeleton key={i} className="h-3" style={{ width: `${w}%` }} />)}
          <Skeleton className="my-4 h-28 w-full rounded-xl" />
          {[100, 92, 70].map((w, i) => <Skeleton key={i} className="h-3" style={{ width: `${w}%` }} />)}
        </div>
      </div>
      <OutlineSkeleton />
    </div>
  );
}

export default function LessonView({ course, lesson }: { course: string; lesson: string }) {
  const router = useRouter();
  const lessonQ = useLearn<LessonDetail>(`/api/learn/courses/${encodeURIComponent(course)}/lessons/${encodeURIComponent(lesson)}`);
  const outline = useLearn<CourseDetail>(`/api/learn/courses/${encodeURIComponent(course)}`);
  const [busy, setBusy] = useState(false);
  const [sidebar, setSidebar] = useState(true);
  const scroller = useRef<HTMLDivElement>(null);
  const { reload: reloadLesson } = lessonQ;
  const { reload: reloadOutline } = outline;

  useEffect(() => {
    scroller.current?.scrollTo({ top: 0 });
  }, [lesson]);

  const refresh = useCallback((fresh: NewAchievement[]) => {
    announceAchievements(fresh);
    reloadLesson();
    reloadOutline();
  }, [reloadLesson, reloadOutline]);

  const d = lessonQ.data;

  async function completeAndContinue() {
    setBusy(true);
    try {
      const r = await api<CompleteResult>(`/api/learn/courses/${encodeURIComponent(course)}/lessons/${encodeURIComponent(lesson)}/complete`, { method: "POST" });
      toast.success(`${d ? capitalized(stepNoun(d.course.kind)) : "Lesson"} marked complete`);
      refresh(r.new_achievements);
      if (d?.next) router.push(`/learn/${course}/${d.next.slug}`);
    } catch (e) {
      toast.error(e);
    } finally {
      setBusy(false);
    }
  }

  if (lessonQ.error) return <LearnError what="lesson" notFound={lessonQ.notFound} message={lessonQ.error} />;
  if (!d) return <LessonSkeleton />;

  const done = d.progress.completed;
  const noun = stepNoun(d.course.kind);
  const courseDone = outline.data !== null && outline.data.completed_count === outline.data.lesson_count;
  const first = d.blocks[0];
  const introduction = first?.type === "markdown" && !first.text.trimStart().startsWith("#");

  return (
    <div className="flex h-full min-h-0">
      <div className="flex min-w-0 flex-1 flex-col">
        <div className="mx-auto w-full max-w-[892px] shrink-0 px-6 pt-6">
          <PageHeader icon={<GraduationCap />} iconHue="amber" title={d.title}
            breadcrumb={[{ label: "Learn", href: "/learn" }, { label: d.course.title }, { label: d.title }]}
            description={(
              <span className="flex flex-wrap items-center gap-2">
                <Badge tone="info">{capitalized(noun)} {d.index + 1} of {d.total}</Badge>
                <Badge icon={<Clock />}>{d.minutes} min</Badge>
                {done && <Badge tone="ok" icon={<CircleCheck />}>Completed</Badge>}
              </span>
            )}
            actions={!sidebar && <IconButton label="Show lesson sidebar" icon={<PanelRightOpen />} onClick={() => setSidebar(true)} />} />
        </div>

        <div className="mx-auto flex min-h-0 w-full max-w-[892px] flex-1 flex-col px-6">
          <div ref={scroller} className="min-h-0 flex-1 overflow-y-auto pb-6 pr-2">
            <SampleDataNotice course={d.course.slug} />
            {d.blocks.map((b, i) => (b.type === "sql"
              ? <RunnableSql key={`${d.slug}-${i}`} sql={b.sql} />
              : <Markdown key={`${d.slug}-${i}`} text={i === 0 && introduction ? `## Introduction\n\n${b.text}` : b.text} />))}

            {d.quiz && <Quiz key={d.slug} course={d.course.slug} lesson={d} onResult={(r: QuizResult) => refresh(r.new_achievements)} />}

            <div className={cx("mt-8 flex flex-wrap items-center gap-4 rounded-xl border p-4 shadow-[var(--shadow-card)]",
              done ? "border-[var(--accent-4-line)] bg-[var(--ok-bg)]" : "border-[var(--line)] bg-[var(--surface-1)]")}>
              <IconTile icon={done ? <CircleCheck /> : <Flag />} hue={done ? "emerald" : "blue"} size="lg" glow={done} />
              <div className="min-w-[200px] flex-1">
                <div className="font-semibold leading-5">{done ? `${capitalized(noun)} complete` : "Track your progress"}</div>
                <div className="leading-5 text-[var(--muted)]">
                  {done
                    ? `Completed ${when(d.progress.completed_at as string)}.`
                    : d.quiz ? `Pass the quiz (${d.quiz.pass_mark}% to pass) to mark this ${noun} complete.` : `Mark this ${noun} complete so you can pick up where you left off.`}
                </div>
              </div>
              {!done && !d.quiz && <Button variant="primary" loading={busy} onClick={completeAndContinue}>{d.next ? "Complete & continue" : "Complete"}</Button>}
              {done && d.next && <Button variant="primary" href={`/learn/${d.course.slug}/${d.next.slug}`} iconRight={<ChevronRight />}>Continue</Button>}
            </div>

            {courseDone && (
              <div className="mt-4 flex items-center gap-4 rounded-xl border border-[var(--accent-5-line)] bg-[var(--warn-bg)] p-4">
                <IconTile icon={<Trophy />} hue="amber" size="lg" glow />
                <div>
                  <div className="font-semibold">You finished {d.course.title}.</div>
                  <div className="mt-0.5 text-[var(--muted)]">
                    <Link href="/learn" className="text-[var(--accent-text)] hover:underline">Pick what to learn next</Link> or check your <Link href="/learn/achievements" className="text-[var(--accent-text)] hover:underline">achievements</Link>.
                  </div>
                </div>
              </div>
            )}

            <div className="mt-8"><Helpful target={{ page: "lesson", course: d.course.slug, lesson: d.slug }} /></div>
          </div>
        </div>

        <div className="mx-auto w-full max-w-[892px] shrink-0 px-6 pb-3">
          <nav aria-label="Lesson navigation" className="grid grid-cols-2 gap-3 border-t border-[var(--divider)] pt-3">
            {d.prev ? (
              <Link href={`/learn/${d.course.slug}/${d.prev.slug}`} className="flex min-w-0 flex-col items-start rounded-lg border border-[var(--line)] bg-[var(--surface-1)] px-3 py-2 hover:border-[var(--line-strong)] hover:bg-[var(--hover)]">
                <span className="inline-flex items-center gap-1 text-[12px] text-[var(--muted)]"><ChevronLeft size={14} aria-hidden />Previous</span>
                <span className="max-w-full truncate font-medium">{d.prev.title}</span>
              </Link>
            ) : <span />}
            {d.next ? (
              <Link href={`/learn/${d.course.slug}/${d.next.slug}`} className="flex min-w-0 flex-col items-end rounded-lg border border-[var(--line)] bg-[var(--surface-1)] px-3 py-2 text-right hover:border-[var(--line-strong)] hover:bg-[var(--hover)]">
                <span className="inline-flex items-center gap-1 text-[12px] text-[var(--muted)]">Next<ChevronRight size={14} aria-hidden /></span>
                <span className="max-w-full truncate font-medium">{d.next.title}</span>
              </Link>
            ) : (
              <Link href="/learn" className="flex flex-col items-end rounded-lg border border-[var(--line)] bg-[var(--surface-1)] px-3 py-2 text-right hover:border-[var(--line-strong)] hover:bg-[var(--hover)]">
                <span className="inline-flex items-center gap-1 text-[12px] text-[var(--muted)]">Done<ChevronRight size={14} aria-hidden /></span>
                <span className="font-medium">Back to Learn</span>
              </Link>
            )}
          </nav>
        </div>
      </div>

      {sidebar && (outline.data ? <Outline course={outline.data} current={d.slug} onCollapse={() => setSidebar(false)} /> : !outline.error && <OutlineSkeleton />)}
    </div>
  );
}
