// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

export type Color = "purple" | "blue" | "green" | "orange" | "pink" | "teal";
export type CourseIconKey = "sql" | "dbt" | "dashboard" | "jobs" | "catalog" | "spark";
export type Kind = "course" | "tutorial" | "demo" | "tour";

export type CourseSummary = {
  slug: string;
  title: string;
  summary: string;
  kind: Kind;
  category: string;
  level: string;
  color: Color;
  icon: CourseIconKey;
  minutes: number;
  lesson_count: number;
  completed_count: number;
  percent: number;
  /** Lesson a card opens: the first one not completed yet, or the first one once the course is finished. */
  start_lesson: string;
};

export type NewAchievement = { id: string; title: string; description: string };

export type Overview = { courses: CourseSummary[]; new_achievements: NewAchievement[] };

export type LessonItem = {
  slug: string;
  title: string;
  summary: string;
  minutes: number;
  section: string;
  question_count: number;
  practice_count: number;
  completed: boolean;
  completed_at: string | null;
  best_score: number | null;
  quiz_passed: boolean;
};

export type CourseDetail = CourseSummary & { learn: string[]; lessons: LessonItem[] };

type Block = { type: "markdown"; text: string } | { type: "sql"; sql: string };
type Question = { question: string; choices: string[]; multiple: boolean };
type LessonLink = { slug: string; title: string };

export type LessonDetail = {
  slug: string;
  title: string;
  summary: string;
  minutes: number;
  blocks: Block[];
  quiz: { pass_mark: number; questions: Question[] } | null;
  course: { slug: string; title: string; kind: Kind };
  index: number;
  total: number;
  prev: LessonLink | null;
  next: LessonLink | null;
  progress: { completed: boolean; completed_at: string | null; attempts: number; best_score: number | null; quiz_passed: boolean };
};

export type QuizResult = {
  score: number;
  correct: number;
  total: number;
  pass_mark: number;
  passed: boolean;
  results: { correct: boolean; explanation: string }[];
  lesson_completed: boolean;
  course_completed: boolean;
  new_achievements: NewAchievement[];
};

export type CompleteResult = { completed: boolean; completed_at: string; course_completed: boolean; new_achievements: NewAchievement[] };

export type Achievement = {
  id: string;
  group: "learning" | "product";
  title: string;
  description: string;
  target: number;
  current: number;
  unlocked_at: string | null;
};

export type AchievementsPayload = {
  stats: { achievements_unlocked: number; achievements_total: number };
  achievements: Achievement[];
  new_achievements: NewAchievement[];
};

export type ExecResult = {
  columns: { name: string; type: string }[];
  rows: unknown[][];
  row_count: number;
  truncated: boolean;
  duration_ms: number;
};
