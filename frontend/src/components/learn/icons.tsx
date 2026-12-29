// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import {
  Award, BellRing, CalendarClock, CirclePlay, Compass, Database, FileText, Flag, Flame, GitFork, GraduationCap, Layers, LayoutDashboard,
  Library, Map as MapIcon, NotebookPen, Route, Sparkles, Table2, Terminal, Trophy, Upload, Workflow, Zap, Star, type LucideIcon, type LucideProps,
} from "lucide-react";
import type { CourseIconKey } from "./types";

/** Cover icon of a course, chosen by the `icon` key of its course.yaml. */
export const COURSE_ICON: Record<CourseIconKey, LucideIcon> = {
  sql: Database,
  dbt: GitFork,
  dashboard: LayoutDashboard,
  jobs: Workflow,
  catalog: Library,
  spark: Sparkles,
};

const ACHIEVEMENT_ICON: Record<string, LucideIcon> = {
  first_steps: Flag,
  quick_learner: Zap,
  quiz_champion: Trophy,
  perfect_score: Star,
  course_complete: GraduationCap,
  course_collector: Layers,
  on_a_roll: Flame,
  query_runner: Terminal,
  query_author: FileText,
  notebook_builder: NotebookPen,
  table_maker: Table2,
  dashboard_builder: LayoutDashboard,
  dashboard_publisher: Upload,
  alert_setter: BellRing,
  catalog_explorer: Compass,
  job_runner: Workflow,
  job_scheduler: CalendarClock,
  pipeline_starter: Route,
  dbt_runner: GitFork,
  demo_explorer: CirclePlay,
  tour_taker: MapIcon,
};

/** Badge icon of an achievement id; an id the table does not know gets the generic award. */
export function AchievementIcon({ id, ...props }: { id: string } & LucideProps) {
  const Icon = ACHIEVEMENT_ICON[id] ?? Award;
  return <Icon {...props} />;
}
