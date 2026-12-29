// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { LearnMore } from "@/components/help/LearnMore";
import { ConfigList } from "../ConfigList";
import { blankTaxonomy } from "../starters";
import { TAXONOMY_TEMPLATES } from "./templates";

const INTRO = "A taxonomy is a tree of labels that documents are sorted into, for example finance/invoice. Start from a template or a blank tree, describe each label, and let reviewers' corrections train a fast local model over time.";

/** `/docintel/<project>/taxonomies`: the project's classification taxonomies. */
export function TaxonomiesList() {
  return (
    <div className="flex flex-col gap-4">
      <p className="text-[var(--muted)]">{INTRO} <LearnMore doc="docintel" anchor="classification-taxonomies" /></p>
      <ConfigList kind="taxonomy" blank={blankTaxonomy} templates={TAXONOMY_TEMPLATES} intro={INTRO} />
    </div>
  );
}
