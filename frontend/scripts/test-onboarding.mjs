// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * Unit tests for the pure parts of the setup companion UI: step state rules, grouping, form values and the welcome answers.
 * Run from the repository root with plain Node 22 (no build, no dependencies):
 *
 *   node --experimental-strip-types frontend/scripts/test-onboarding.mjs
 *
 * Exits 0 when every assertion holds, 1 otherwise, and prints a summary either way.
 */
import {
  STATE_META, buildParams, currentStep, groupByPhase, initialValues, isApplicable, isOpen, neighbours, newKey, overallPercent, parseEmails,
  profileLine, profileReady, showValue, stepsLeft, toggleCompliance, toggleGoal, validateValues,
} from "../src/components/onboarding/model.ts";
import { TIPS, tipFor } from "../src/components/onboarding/tips.ts";

let passed = 0;
const failures = [];
function check(name, ok, detail) {
  if (ok) { passed++; return; }
  failures.push(detail === undefined ? name : `${name}: ${detail}`);
}
const eq = (name, actual, expected) => check(name, JSON.stringify(actual) === JSON.stringify(expected), `got ${JSON.stringify(actual)}, want ${JSON.stringify(expected)}`);

const step = (id, phase, state) => ({ id, phase, state, title: id });

// --- every state has copy and a tone, and no em dash sneaks in
for (const s of ["not_started", "in_progress", "done", "needs_input", "skipped", "not_applicable", "blocked"]) {
  check(`meta ${s}`, !!STATE_META[s]?.label && !!STATE_META[s]?.hint);
  check(`no em dash ${s}`, !/\u2014/.test(STATE_META[s].label + STATE_META[s].hint));
}

// --- open and applicable
eq("done is not open", isOpen({ state: "done" }), false);
eq("skipped is not open", isOpen({ state: "skipped" }), false);
eq("not_applicable is not open", isOpen({ state: "not_applicable" }), false);
eq("needs_input is open", isOpen({ state: "needs_input" }), true);
eq("blocked is open", isOpen({ state: "blocked" }), true);
eq("not_applicable is not applicable", isApplicable({ state: "not_applicable" }), false);

// --- grouping keeps server phase order and drops empty phases
const phases = [{ id: "a" }, { id: "b" }, { id: "c" }];
const steps = [step("c.1", "c", "done"), step("a.1", "a", "not_started"), step("a.2", "a", "done")];
eq("groups drop empty", groupByPhase(phases, steps).map((g) => g.phase.id), ["a", "c"]);
eq("group steps", groupByPhase(phases, steps)[0].steps.map((s) => s.id), ["a.1", "a.2"]);

// --- current step: the server's pick while open, otherwise the first open that is not blocked
const list = [step("x.1", "x", "done"), step("x.2", "x", "blocked"), step("x.3", "x", "in_progress")];
eq("server pick", currentStep({ steps: list, next_step: "x.3" })?.id, "x.3");
eq("done pick falls back", currentStep({ steps: list, next_step: "x.1" })?.id, "x.3");
eq("no pick falls back", currentStep({ steps: list, next_step: null })?.id, "x.3");
eq("all blocked still returns one", currentStep({ steps: [step("y", "x", "blocked")], next_step: null })?.id, "y");
eq("nothing open", currentStep({ steps: [step("z", "x", "done")], next_step: null }), null);

// --- percent
eq("percent empty", overallPercent([]), 100);
eq("percent ignores not applicable", overallPercent([step("1", "p", "done"), step("2", "p", "not_applicable")]), 100);

// --- steps left: an admin hears the readiness list (the same number as the score, the list and the summary), a role view its own open steps
{
  const mixed = [step("a", "p", "done"), step("b", "p", "needs_input"), step("c", "p", "skipped"), step("d", "p", "not_applicable"), step("e", "p", "blocked")];
  eq("left admin follows the readiness list", stepsLeft({ mode: "admin", steps: mixed, readiness: { score: 20, remaining: [{ step_id: "b" }, { step_id: "e" }] } }), 2);
  eq("left admin none", stepsLeft({ mode: "admin", steps: mixed, readiness: { score: 100, remaining: [] } }), 0);
  eq("left role counts open applicable steps", stepsLeft({ mode: "role", steps: mixed, readiness: { score: 0, remaining: [] } }), 2);
}
eq("percent half", overallPercent([step("1", "p", "done"), step("2", "p", "needs_input")]), 50);

// --- neighbours skip steps that do not apply
const nb = neighbours([step("1", "p", "done"), step("2", "p", "not_applicable"), step("3", "p", "done")], "3");
eq("prev skips not applicable", nb.prev?.id, "1");
eq("no next at end", nb.next, null);
eq("unknown id", neighbours(list, "nope"), { prev: null, next: null });

// --- emails
eq("emails split", parseEmails("a@x.io, b@x.io;c@x.io\nd@x.io").valid, ["a@x.io", "b@x.io", "c@x.io", "d@x.io"]);
eq("emails dedupe case", parseEmails("A@x.io a@x.io").valid, ["A@x.io"]);
eq("emails invalid", parseEmails("good@x.io bad").invalid, ["bad"]);

// --- form values
const fields = [
  { name: "n", label: "N", type: "number", options: [], required: true, default: 5, help: "" },
  { name: "t", label: "T", type: "text", options: [], required: false, default: null, help: "" },
  { name: "s", label: "S", type: "select", options: [["a", "A"], ["b", "B"]], required: true, default: null, help: "" },
  { name: "g", label: "G", type: "toggle", options: [], required: false, default: true, help: "" },
  { name: "e", label: "E", type: "email-list", options: [], required: false, default: null, help: "" },
  { name: "m", label: "M", type: "multiselect", options: [["x", "X"], ["y", "Y"]], required: true, default: ["x"], help: "" },
];
const init = initialValues(fields);
eq("initial number", init.n, "5");
eq("initial required select takes first option", init.s, "a");
eq("initial toggle", init.g, true);
eq("initial multiselect", init.m, ["x"]);
eq("valid by default", validateValues(fields, init), {});
eq("required text", validateValues(fields, { ...init, n: " " }).n, "This is required.");
eq("number check", validateValues(fields, { ...init, n: "abc" }).n, "Enter a number.");
check("email error names the bad address", /bad/.test(validateValues(fields, { ...init, e: "bad" }).e ?? ""));
eq("multiselect required", validateValues(fields, { ...init, m: [] }).m, "Choose at least one.");
eq("params", buildParams(fields, { ...init, t: "  ", e: "a@x.io b@x.io", g: false }), { n: 5, s: "a", g: false, e: ["a@x.io", "b@x.io"], m: ["x"] });

// --- welcome answers
eq("goals add", toggleGoal(["bi"], "etl"), ["bi", "etl"]);
eq("goals remove", toggleGoal(["bi", "etl"], "bi"), ["etl"]);
eq("none clears the rest", toggleCompliance(["gdpr", "hipaa"], "none"), ["none"]);
eq("regime clears none", toggleCompliance(["none"], "hipaa"), ["hipaa"]);
eq("none twice clears", toggleCompliance(["none"], "none"), []);
eq("regime toggles off", toggleCompliance(["gdpr", "hipaa"], "gdpr"), ["hipaa"]);
eq("not ready without goals", profileReady({ industry: "retail", company_size: "1-10", goals: [], sensitivity: "internal", region: "us" }), false);
eq("ready", profileReady({ industry: "retail", company_size: "1-10", goals: ["bi"], sensitivity: "internal", region: "us" }), true);
const options = { industries: [{ id: "healthcare", label: "Healthcare" }], company_sizes: [{ id: "51-200", label: "51-200" }], sensitivities: [{ id: "regulated", label: "Regulated" }] };
eq("profile line", profileLine({ industry: "healthcare", company_size: "51-200", sensitivity: "regulated", goals: [], compliance: [] }, options), "Healthcare, 51-200 people, regulated data");
eq("profile line empty", profileLine(null, options), "");

// --- preview values
eq("show prefers server text", showValue("Internal (default)", "Internal"), "Internal (default)");
eq("show list", showValue(undefined, ["a", "b"]), "a, b");
eq("show bool", showValue(undefined, true), "On");
eq("show null", showValue(undefined, null), "Not set");
eq("show object list by name", showValue(undefined, [{ name: "Analysts", description: "x" }, { name: "Clinical Data" }]), "Analysts, Clinical Data");
eq("show object list by term", showValue(undefined, [{ term: "PHI", definition: "x" }]), "PHI");
eq("show object list by category", showValue(undefined, [{ category: "credit_card", mask: "redact" }]), "credit_card");
eq("show empty list", showValue(undefined, []), "None");

// --- idempotency keys fit the API's 8 to 64 characters and differ
const k1 = newKey();
const k2 = newKey();
check("key length", k1.length >= 8 && k1.length <= 64, k1);
check("keys differ", k1 !== k2);

// --- page tips
check("tips have unique ids", new Set(TIPS.map((t) => t.id)).size === TIPS.length);
check("tips have no em dash", TIPS.every((t) => !/\u2014/.test(t.title + t.body)));
eq("tip for nested route", tipFor("/sql/anything")?.id, "sql");
eq("no tip for home", tipFor("/"), null);
eq("prefix only on segment boundary", tipFor("/sqlx"), null);

console.log(`${passed} assertions passed${failures.length ? `, ${failures.length} failed` : ""}`);
for (const f of failures) console.log(`FAIL ${f}`);
process.exit(failures.length ? 1 : 0);
