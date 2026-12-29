// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Check, CircleCheck, CircleX, ListChecks, RotateCcw } from "lucide-react";
import { useState } from "react";
import { api } from "@/app/lib";
import { Badge, Button, IconTile, cx, toast } from "@/components/shell";
import type { LessonDetail, QuizResult } from "./types";

/** Quiz text uses `backticks` for code, like the lesson markdown. */
function Inline({ text }: { text: string }) {
  return (
    <>
      {text.split("`").map((part, i) => (i % 2 === 1
        ? <code key={i} className="mono rounded bg-[var(--surface-3)] px-1 py-0.5 text-[12px] text-[var(--accent-text)] shadow-[inset_0_0_0_1px_var(--line)]">{part}</code>
        : <span key={i}>{part}</span>))}
    </>
  );
}

/**
 * Quiz of one lesson. The browser only ever holds the questions and the learner's picks: answers are graded by the
 * server, which returns right or wrong and an explanation for each question once the quiz is submitted.
 */
export default function Quiz({ course, lesson, onResult }: { course: string; lesson: LessonDetail; onResult: (r: QuizResult) => void }) {
  const quiz = lesson.quiz;
  const questions = quiz?.questions ?? [];
  const [picks, setPicks] = useState<number[][]>(() => questions.map(() => []));
  const [result, setResult] = useState<QuizResult | null>(null);
  const [busy, setBusy] = useState(false);
  if (!quiz) return null;

  const locked = result !== null;
  const ready = picks.every((p) => p.length > 0);
  const answered = picks.filter((p) => p.length > 0).length;

  function pick(q: number, choice: number, multiple: boolean) {
    if (locked) return;
    setPicks((all) => all.map((p, i) => {
      if (i !== q) return p;
      if (!multiple) return [choice];
      return p.includes(choice) ? p.filter((c) => c !== choice) : [...p, choice].sort();
    }));
  }

  async function submit() {
    setBusy(true);
    try {
      const r = await api<QuizResult>(`/api/learn/courses/${course}/lessons/${lesson.slug}/quiz`, { method: "POST", body: JSON.stringify({ answers: picks }) });
      setResult(r);
      onResult(r);
    } catch (e) {
      toast.error(e);
    } finally {
      setBusy(false);
    }
  }

  function retry() {
    setResult(null);
    setPicks(questions.map(() => []));
  }

  const best = lesson.progress.best_score;

  return (
    <section aria-label="Quiz" className="mt-8 overflow-hidden rounded-xl border border-[var(--line)] bg-[var(--surface-1)] shadow-[var(--shadow-card)]">
      <div className="flex flex-wrap items-center gap-3 border-b border-[var(--divider)] bg-[var(--raised)] px-4 py-3">
        <IconTile icon={<ListChecks />} hue="violet" />
        <div className="min-w-0 flex-1">
          <h2 className="text-[16px] font-semibold leading-6">Quiz</h2>
          <div className="text-[12px] leading-4 text-[var(--muted)]">{quiz.questions.length} questions, {quiz.pass_mark}% to pass</div>
        </div>
        {best !== null && !result && (
          <Badge tone={lesson.progress.quiz_passed ? "ok" : "neutral"} dot>Best score {best}%{lesson.progress.quiz_passed ? ", passed" : ""}</Badge>
        )}
      </div>

      <ol className="space-y-6 p-4">
        {quiz.questions.map((q, qi) => {
          const graded = result?.results[qi];
          return (
            <li key={qi}>
              <fieldset>
                <legend className="mb-2 flex items-start gap-2.5 font-semibold">
                  <span className="grid size-5 shrink-0 place-items-center rounded-full bg-[var(--tag-bg)] text-[11px] tabular-nums text-[var(--muted)]">{qi + 1}</span>
                  <span className="leading-5"><Inline text={q.question} /></span>
                </legend>
                {q.multiple && <div className="mb-2 ml-7 text-[12px] leading-4 text-[var(--muted)]">Select all that apply</div>}
                <div className="ml-7 space-y-1.5">
                  {q.choices.map((c, ci) => {
                    const on = picks[qi].includes(ci);
                    const tone = graded && on ? (graded.correct ? "ok" : "err") : null;
                    return (
                      <label key={ci} className={cx("group relative flex items-start gap-3 rounded-lg border px-3 py-2.5 focus-within:outline focus-within:outline-2 focus-within:outline-[var(--focus)]",
                        tone === "ok" ? "border-[var(--ok)] bg-[var(--ok-bg)]" : tone === "err" ? "border-[var(--err)] bg-[var(--err-bg)]"
                          : on ? "border-[var(--accent-line)] bg-[var(--selected)]" : "border-[var(--line)] bg-[var(--surface-2)]",
                        locked ? "cursor-default" : "cursor-pointer hover:border-[var(--line-strong)] hover:bg-[var(--hover)]")}>
                        <input type={q.multiple ? "checkbox" : "radio"} name={`q${qi}`} checked={on} disabled={locked} className="sr-only"
                          onChange={() => pick(qi, ci, q.multiple)} />
                        <span aria-hidden className={cx("mt-0.5 grid size-4 shrink-0 place-items-center border-[1.5px] transition-colors",
                          q.multiple ? "rounded" : "rounded-full",
                          on ? "border-transparent bg-[image:var(--grad-primary)] text-[var(--on-grad)] shadow-[var(--glow-soft)]" : "border-[var(--control-border)] group-hover:border-[var(--muted)]")}>
                          {on && <Check size={11} strokeWidth={3} />}
                        </span>
                        <span className="leading-5"><Inline text={c} /></span>
                      </label>
                    );
                  })}
                </div>
              </fieldset>
              {graded && (
                <div className={cx("ml-7 mt-2 flex items-start gap-2.5 rounded-lg border px-3 py-2.5",
                  graded.correct ? "border-[var(--accent-4-line)] bg-[var(--ok-bg)]" : "border-[var(--accent-6-line)] bg-[var(--err-bg)]")}>
                  <span className={cx("mt-0.5 shrink-0", graded.correct ? "text-[var(--ok)]" : "text-[var(--err)]")}>
                    {graded.correct ? <CircleCheck size={16} aria-hidden /> : <CircleX size={16} aria-hidden />}
                  </span>
                  <span className="leading-5"><b>{graded.correct ? "Correct." : "Not quite."}</b> <Inline text={graded.explanation} /></span>
                </div>
              )}
            </li>
          );
        })}
      </ol>

      <div className="flex flex-wrap items-center gap-3 border-t border-[var(--divider)] bg-[var(--raised)] px-4 py-3">
        {!result && <Button variant="primary" loading={busy} disabled={!ready} onClick={submit}>{busy ? "Checking" : "Submit answers"}</Button>}
        {!result && !ready && <span className="text-[var(--muted)]">Answer every question to submit ({answered} of {quiz.questions.length} answered).</span>}
        {result && (
          <>
            <div className={cx("flex items-center gap-2 font-semibold", result.passed ? "text-[var(--ok)]" : "text-[var(--err)]")} role="status">
              {result.passed ? <CircleCheck size={18} aria-hidden /> : <CircleX size={18} aria-hidden />}
              {result.correct} of {result.total} correct, {result.score}%. {result.passed ? "You passed." : `You need ${result.pass_mark}% to pass.`}
            </div>
            <Button icon={<RotateCcw />} onClick={retry} className="ml-auto">{result.passed ? "Retake quiz" : "Try again"}</Button>
          </>
        )}
      </div>
    </section>
  );
}
