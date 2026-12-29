// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import type { ConfigTemplate } from "../ConfigList";
import { blankPolicy, newRule } from "../starters";
import type { Policy, PolicyAction, PolicyRule } from "../types";

const flag = (reason: string, priority = "normal"): PolicyAction => ({ type: "flag_review", params: { priority, reason } });
const approve: PolicyAction = { type: "auto_approve", params: {} };

function policy(name: string, description: string, rules: PolicyRule[], patch: Partial<Policy> = {}): Policy {
  return { ...blankPolicy(), name, description, rules, ...patch };
}

/** The condition shared by the "confident" templates: the classifier and the extractor are sure, nothing is missing, no personal data. */
const CONFIDENT = "confidence >= 0.9 and len(missing) == 0 and pii_count == 0 and not needs_review";

/** Ready made rules the Add rule menu offers. Every expression is in the decision expression language. */
export const RULE_SNIPPETS: { id: string; label: string; description: string; rule: () => PolicyRule }[] = [
  {
    id: "approve-confident", label: "Approve when confident", description: "High confidence, nothing missing, no personal data.",
    rule: () => newRule("approve-confident", { name: "Approve when confident", when: CONFIDENT, then: [approve], stop: true }),
  },
  {
    id: "review-missing", label: "Review when fields are missing", description: "At least one field was not found.",
    rule: () => newRule("review-missing", { name: "Review when fields are missing", when: "len(missing) > 0", then: [flag("Fields are missing")] }),
  },
  {
    id: "review-low-confidence", label: "Review when confidence is low", description: "Below 60% overall.",
    rule: () => newRule("review-low-confidence", { name: "Review when confidence is low", when: "confidence < 0.6", then: [flag("Low confidence", "high")], stop: true }),
  },
  {
    id: "tag-personal-data", label: "Tag personal data", description: "Personal data was detected in the text.",
    rule: () => newRule("tag-personal-data", { name: "Tag personal data", when: "pii_count > 0", then: [{ type: "tag", params: { tags: ["contains-pii"] } }] }),
  },
];

export const POLICY_TEMPLATES: ConfigTemplate[] = [
  {
    id: "auto-approve", label: "Auto-approve when confident", description: "Accepts documents that are confident, complete and free of personal data; sends everything else to review.",
    body: policy("Auto-approve when confident", "Accepts confident, complete documents without personal data. Everything else goes to a person.", [
      newRule("auto-approve", { name: "Confident and complete", description: "Confidence of at least 90%, no missing fields, no personal data.", when: CONFIDENT, then: [approve], stop: true }),
      newRule("missing-fields", { name: "Fields are missing", when: "len(missing) > 0", then: [flag("Required fields are missing")] }),
    ], { default: [flag("Not confident enough to approve automatically")] }),
  },
  {
    id: "route-by-type", label: "Route by document type", description: "Sends each kind of document to the team that handles it. Edit the labels and teams to match your taxonomy.",
    body: policy("Route by document type", "Sends invoices and contracts to their teams and everything else to review.", [
      newRule("invoices", { name: "Invoices", when: "label == \"invoice\" and label_confidence >= 0.8", then: [{ type: "route", params: { to: "team", target: "accounts-payable", priority: "normal", reason: "Invoice" } }], stop: true }),
      newRule("contracts", { name: "Contracts", when: "label == \"contract\" and label_confidence >= 0.8", then: [{ type: "route", params: { to: "team", target: "legal", priority: "high", reason: "Contract" } }], stop: true }),
    ], { default: [flag("Unknown or uncertain document type")] }),
  },
  {
    id: "escalate-large-amounts", label: "Escalate large amounts", description: "Urgent review and a notification when the total is large; small, well extracted totals are approved.",
    body: policy("Escalate large amounts", "Escalates totals above 10,000 and approves small, clearly extracted ones.", [
      newRule("large-amount", {
        name: "Large amount", description: "Edit the field name and the limit to match your schema.", when: "field(\"total\", 0) > 10000",
        then: [flag("Amount above 10,000", "urgent"), { type: "notify", params: { title: "Large amount: {{filename}}", kind: "warning" } }], stop: true,
      }),
      newRule("small-and-sure", { name: "Small and well extracted", when: "conf(\"total\") >= 0.9 and field(\"total\", 0) <= 10000 and len(missing) == 0", then: [approve], stop: true }),
    ], { default: [flag("Needs a look")] }),
  },
  {
    id: "personal-data", label: "Handle personal data", description: "Tags documents with personal data and sends them to review at high priority.",
    body: policy("Handle personal data", "Documents with personal data are tagged and reviewed; the rest follow the confidence of the extraction.", [
      newRule("personal-data", { name: "Personal data found", when: "pii_count > 0", then: [{ type: "tag", params: { tags: ["contains-pii"] } }, flag("Personal data found", "high")], stop: true }),
      newRule("confident", { name: "Confident and complete", when: "confidence >= 0.85 and len(missing) == 0", then: [approve], stop: true }),
    ], { default: [flag("Not confident enough to approve automatically")] }),
  },
  {
    id: "second-opinion", label: "Second opinion from a model", description: "Rules decide first; a model is asked only when no rule fired or confidence is low.",
    body: policy("Second opinion from a model", "Confident documents are approved by rule. For the rest a model gives a second opinion.", [
      newRule("auto-approve", { name: "Confident and complete", when: CONFIDENT, then: [approve], stop: true }),
    ], {
      default: [flag("Waiting for a person")],
      llm: {
        enabled: true, when_confidence_below: 0.6, allowed_actions: ["flag_review", "route", "auto_approve", "reject"], model: null,
        instructions: "Approve only when every required field is present and consistent with the document type. Send anything unclear to review.",
      },
    }),
  },
];
