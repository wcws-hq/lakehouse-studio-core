// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import type { ReactNode } from "react";
import { BookOpen, Boxes, Database, FileCode2, GitBranch, LayoutDashboard, Repeat, ScanText, ShieldCheck, Terminal, Workflow } from "lucide-react";
import type { Hue } from "@/components/shell";
import type { TaskType } from "./types";

/** `hue` colors the task type everywhere it appears: the add-task menu, graph nodes and run timelines. */
export type TaskTypeInfo = { type: TaskType; label: string; description: string; group: string; icon: ReactNode; hue: Hue };

/** Task types the add-task menu offers, in menu order. Every one of them can be executed by the backend. */
export const TASK_TYPES: TaskTypeInfo[] = [
  { type: "notebook", label: "Notebook", description: "Run a notebook", group: "Code files", icon: <BookOpen />, hue: "violet" },
  { type: "python", label: "Python script", description: "Run a Python script", group: "Code files", icon: <FileCode2 />, hue: "amber" },
  { type: "sql", label: "SQL query", description: "Run a SQL statement", group: "Code files", icon: <Database />, hue: "cyan" },
  { type: "shell", label: "Shell command", description: "Run a shell command on a host over SSH", group: "Code files", icon: <Terminal />, hue: "blue" },
  { type: "dbt", label: "dbt", description: "Run dbt commands on the project", group: "Transformation", icon: <Boxes />, hue: "emerald" },
  { type: "run_job", label: "Run Job", description: "Trigger another job in this workspace", group: "Advanced", icon: <Workflow />, hue: "rose" },
  { type: "if_else", label: "If/else condition", description: "Evaluate a condition to decide which tasks proceed", group: "Advanced", icon: <GitBranch />, hue: "rose" },
  { type: "for_each", label: "For each", description: "Run a task once for every input in a list", group: "Advanced", icon: <Repeat />, hue: "rose" },
  { type: "dashboard", label: "Dashboard", description: "Refresh a published dashboard and notify subscribers", group: "Dashboards", icon: <LayoutDashboard />, hue: "violet" },
  { type: "quality", label: "Quality gate", description: "Run an expectation suite and stop dependent tasks when it fails", group: "Data quality", icon: <ShieldCheck />, hue: "emerald" },
  { type: "docintel", label: "Document Intelligence", description: "Read, extract from, classify and route the documents of a volume folder", group: "Documents", icon: <ScanText />, hue: "violet" },
];

export const taskTypeInfo = (type: TaskType): TaskTypeInfo => TASK_TYPES.find((t) => t.type === type) as TaskTypeInfo;
