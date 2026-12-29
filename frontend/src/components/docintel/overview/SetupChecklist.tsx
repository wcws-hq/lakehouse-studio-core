// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { Circle, CircleCheck, ListChecks } from "lucide-react";
import { projectHref } from "../ProjectShell";
import { Card } from "../ui";
import type { ProjectRecord } from "../types";

/** What a new project still needs before documents flow end to end. Disappears once every step is done. */
export function SetupChecklist({ project }: { project: ProjectRecord }) {
  const c = project.counts;
  const s = project.settings;
  const steps = [
    { done: (c.documents ?? 0) > 0, label: "Add documents", hint: "Upload files, register them from a volume or fetch them from a URL.", segment: "documents" },
    { done: (c.schemas ?? 0) > 0, label: "Describe the fields to extract", hint: "A schema lists the fields, their types and how to find them.", segment: "schemas" },
    { done: (c.taxonomies ?? 0) > 0, label: "Define the classes", hint: "A taxonomy sorts documents into labels such as invoice or contract.", segment: "taxonomies" },
    { done: (c.policies ?? 0) > 0, label: "Write a decision policy", hint: "Rules decide which results are approved and which go to a person.", segment: "policies" },
    { done: (c.queues ?? 0) > 0, label: "Create a review queue", hint: "Reviewers accept or correct what the policy is unsure about.", segment: "review" },
    { done: !!(s.default_schema || s.default_taxonomy || s.default_policy), label: "Choose the project defaults", hint: "Documents are processed with the default schema, taxonomy and policy.", segment: "settings" },
  ];
  if (steps.every((st) => st.done)) return null;
  const done = steps.filter((st) => st.done).length;
  return (
    <Card title="Set up this project" hint={`${done} of ${steps.length} steps done`} icon={<ListChecks />} hue="violet">
      <ol className="grid grid-cols-2 gap-x-6 gap-y-2.5 max-xl:grid-cols-1">
        {steps.map((st) => (
          <li key={st.segment} className="flex items-start gap-2.5">
            {st.done ? <CircleCheck size={16} className="mt-0.5 shrink-0 text-[var(--ok)]" aria-label="Done" /> : <Circle size={16} className="mt-0.5 shrink-0 text-[var(--faint)]" aria-label="Not done" />}
            <div className="min-w-0">
              <Link href={projectHref(project.id, st.segment)} className={st.done ? "text-[var(--muted)] hover:text-[var(--text)]" : "font-medium text-[var(--accent-text)] hover:underline"}>{st.label}</Link>
              <div className="text-[12px] text-[var(--muted)]">{st.hint}</div>
            </div>
          </li>
        ))}
      </ol>
    </Card>
  );
}
