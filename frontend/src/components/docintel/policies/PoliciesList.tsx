// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { LearnMore } from "@/components/help/LearnMore";
import { ConfigList } from "../ConfigList";
import { blankPolicy } from "../starters";
import { POLICY_TEMPLATES } from "./templates";

const INTRO = "A decision policy turns the classification and the extracted fields of a document into actions: approve it, route it to a queue, flag it for review, reject it or start a job. Every version can be tried on real documents before it is used.";

/** The Policies tab of a project: the project's decision policies, with templates written in the decision expression language. */
export function PoliciesList() {
  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-[var(--muted)]">
        <p className="min-w-0 flex-1 basis-[320px]">Rules decide what happens to each document. The first rule that fires can stop the rest, and a default applies when none does.</p>
        <LearnMore doc="docintel" anchor="decision-policies" />
      </div>
      <ConfigList kind="policy" blank={blankPolicy} templates={POLICY_TEMPLATES} intro={INTRO} />
    </div>
  );
}
