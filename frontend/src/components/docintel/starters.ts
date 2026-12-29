// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import type { ExtractionSchema, FieldSpec, LabelSpec, Policy, PolicyRule, Taxonomy } from "./types";

/** A field with every optional key at the server default, so the JSON the builders send is complete and diffs stay small. */
export function newField(name: string, patch: Partial<FieldSpec> = {}): FieldSpec {
  return {
    name, type: "string", description: "", required: false, examples: [], aliases: [], instructions: "", enum: null, pattern: null, min_length: null, max_length: null, minimum: null,
    maximum: null, date_order: "auto", currency: null, item_type: null, fields: [], rules: [], engine: "auto", ...patch,
  };
}

export function blankSchema(): ExtractionSchema {
  return { name: "", description: "", instructions: "", strict: true, fields: [newField("field_1", { description: "Describe what this field holds" })] };
}

export function newLabel(name: string, patch: Partial<LabelSpec> = {}): LabelSpec {
  return { name, description: "", examples: [], aliases: [], children: [], ...patch };
}

export function blankTaxonomy(): Taxonomy {
  return {
    name: "", description: "", labels: [newLabel("label_a"), newLabel("label_b")], multi_label: false, scope: "document",
    unknown: { mode: "label", label: "unknown", min_confidence: 0.5 },
    engine: { mode: "auto", min_labeled: 30, local_threshold: 0.7, llm_fallback: true, weights: { llm: 0.5, embedding: 0.2, local: 0.3 }, min_cv_accuracy: 0.6 },
    instructions: "", few_shot: 3,
  };
}

export function newRule(id: string, patch: Partial<PolicyRule> = {}): PolicyRule {
  return { id, name: "", description: "", when: "", then: [{ type: "flag_review", params: {} }], stop: false, enabled: true, ...patch };
}

export function blankPolicy(): Policy {
  return {
    name: "", description: "", rules: [], default: [{ type: "flag_review", params: { reason: "No rule matched" } }], first_match: false,
    llm: { enabled: false, when_confidence_below: 0.6, instructions: "", allowed_actions: ["flag_review", "route", "auto_approve", "reject"], model: null },
  };
}
