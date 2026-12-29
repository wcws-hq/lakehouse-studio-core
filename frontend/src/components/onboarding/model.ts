// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import type { FieldSpec, OnboardingState, Option, PhaseView, Profile, StepState, StepView } from "./types";

/** Everything here is pure (no React, no browser): the node test in scripts/test-onboarding.mjs imports this file directly. */

export type Tone = "neutral" | "info" | "ok" | "warn" | "err" | "violet";

export const STATE_META: Record<StepState, { label: string; tone: Tone; hint: string }> = {
  not_started: { label: "Not started", tone: "neutral", hint: "Nothing here has been set up yet." },
  in_progress: { label: "In progress", tone: "info", hint: "Some of the checks pass. Finish the rest to complete this step." },
  done: { label: "Done", tone: "ok", hint: "Every check passes right now." },
  needs_input: { label: "Needs your input", tone: "warn", hint: "This needs something from outside the platform, such as a key or a server address." },
  skipped: { label: "Skipped", tone: "neutral", hint: "Someone chose to skip this step. You can pick it up again at any time." },
  not_applicable: { label: "Not needed", tone: "neutral", hint: "Your goals and compliance profile say this is not needed." },
  blocked: { label: "Blocked", tone: "violet", hint: "Another step has to be done first." },
};

/** A step the person still has something to do about. */
export function isOpen(step: Pick<StepView, "state">): boolean {
  return step.state !== "done" && step.state !== "skipped" && step.state !== "not_applicable";
}

/** A step that counts toward progress: not hidden by the goals. */
export function isApplicable(step: Pick<StepView, "state">): boolean {
  return step.state !== "not_applicable";
}

/**
 * How many steps are left, as the person is told it. An admin's number is the readiness list itself (applicable, non-optional steps that are not verified), so
 * it agrees with the score, the "What is left" list and the go-live summary; a role view counts the open steps it lists.
 */
export function stepsLeft(state: Pick<OnboardingState, "mode" | "steps" | "readiness">): number {
  return state.mode === "admin" ? state.readiness.remaining.length : state.steps.filter((s) => isApplicable(s) && isOpen(s)).length;
}

export type PhaseGroup = { phase: PhaseView; steps: StepView[] };

/** The phases in server order with their steps. Phases with no step in this person's view are dropped (a role view lists few). */
export function groupByPhase(phases: PhaseView[], steps: StepView[]): PhaseGroup[] {
  return phases
    .map((phase) => ({ phase, steps: steps.filter((s) => s.phase === phase.id) }))
    .filter((g) => g.steps.length > 0);
}

/** The step to send the person to next: the server's pick when it is still open, otherwise the first open step. */
export function currentStep(state: Pick<OnboardingState, "steps" | "next_step">): StepView | null {
  const picked = state.steps.find((s) => s.id === state.next_step);
  if (picked && isOpen(picked)) return picked;
  return state.steps.find((s) => isOpen(s) && s.state !== "blocked") ?? state.steps.find(isOpen) ?? null;
}

/** Done steps over applicable steps, as a whole percent. An empty list is complete. */
export function overallPercent(steps: Pick<StepView, "state">[]): number {
  const applicable = steps.filter(isApplicable);
  if (applicable.length === 0) return 100;
  return Math.round((applicable.filter((s) => s.state === "done").length / applicable.length) * 100);
}

/** The step before and after `id` in the list, for the Back and Next links of a step page. */
export function neighbours(steps: StepView[], id: string): { prev: StepView | null; next: StepView | null } {
  const shown = steps.filter(isApplicable);
  const i = shown.findIndex((s) => s.id === id);
  if (i < 0) return { prev: null, next: null };
  return { prev: shown[i - 1] ?? null, next: shown[i + 1] ?? null };
}

export function labelOf(options: Option[], id: string | null | undefined): string {
  if (!id) return "";
  return options.find((o) => o.id === id)?.label ?? id;
}

/** The server labels some sizes with the word people and some without ("1 to 10 people", "11 to 50"): the line always ends in it once. */
function sizeText(label: string): string {
  return /people$/i.test(label) ? label : `${label} people`;
}

/** `Healthcare and life sciences, 51-200 people, regulated data` for the profile card. Missing answers are left out. */
export function profileLine(profile: Profile | null, options: OnboardingState["options"]): string {
  if (!profile) return "";
  const bits = [
    labelOf(options.industries, profile.industry),
    profile.company_size ? sizeText(labelOf(options.company_sizes, profile.company_size)) : "",
    profile.sensitivity ? `${labelOf(options.sensitivities, profile.sensitivity).toLowerCase()} data` : "",
  ];
  return bits.filter(Boolean).join(", ");
}

/** A fresh idempotency key (8 to 64 characters, as the API wants). */
export function newKey(): string {
  const raw = typeof crypto !== "undefined" && typeof crypto.randomUUID === "function" ? crypto.randomUUID() : `${Date.now().toString(36)}${Math.random().toString(36).slice(2, 12)}`;
  return raw.replace(/-/g, "").slice(0, 32);
}

const EMAIL = /^[^\s@,;]+@[^\s@,;]+\.[^\s@,;]+$/;

/** The addresses in a pasted list (commas, semicolons, spaces or new lines between them), without repeats. */
export function parseEmails(text: string): { valid: string[]; invalid: string[] } {
  const seen = new Set<string>();
  const valid: string[] = [];
  const invalid: string[] = [];
  for (const raw of text.split(/[\s,;]+/)) {
    const v = raw.trim();
    if (!v) continue;
    const key = v.toLowerCase();
    if (seen.has(key)) continue;
    seen.add(key);
    (EMAIL.test(v) ? valid : invalid).push(v);
  }
  return { valid, invalid };
}

export type FieldValues = Record<string, string | boolean | string[]>;

/** The starting value of every field of a form action, as the strings, booleans and lists the inputs hold. */
export function initialValues(fields: FieldSpec[]): FieldValues {
  const out: FieldValues = {};
  for (const f of fields) {
    if (f.type === "toggle") out[f.name] = f.default === true;
    else if (f.type === "multiselect") out[f.name] = Array.isArray(f.default) ? f.default.map(String) : [];
    else if (f.type === "email-list") out[f.name] = Array.isArray(f.default) ? f.default.join("\n") : "";
    else if (f.default === null || f.default === undefined) out[f.name] = f.type === "select" && f.required ? (f.options[0]?.[0] ?? "") : "";
    else out[f.name] = String(f.default);
  }
  return out;
}

/** Problems with the values, by field name. Empty means the form can be sent. The server validates again. */
export function validateValues(fields: FieldSpec[], values: FieldValues): Record<string, string> {
  const errors: Record<string, string> = {};
  for (const f of fields) {
    const v = values[f.name];
    if (f.type === "toggle") continue;
    if (f.type === "multiselect") {
      if (f.required && !(Array.isArray(v) && v.length > 0)) errors[f.name] = "Choose at least one.";
      continue;
    }
    const text = typeof v === "string" ? v.trim() : "";
    if (f.required && text === "") { errors[f.name] = "This is required."; continue; }
    if (text === "") continue;
    if (f.type === "number" && !Number.isFinite(Number(text))) errors[f.name] = "Enter a number.";
    if (f.type === "email-list") {
      const { valid, invalid } = parseEmails(text);
      if (invalid.length) errors[f.name] = `Not an email address: ${invalid.slice(0, 3).join(", ")}${invalid.length > 3 ? " and more" : ""}.`;
      else if (valid.length === 0 && f.required) errors[f.name] = "Add at least one email address.";
    }
  }
  return errors;
}

/** The request params for the values: numbers as numbers, email lists as arrays, empty optional text left out. */
export function buildParams(fields: FieldSpec[], values: FieldValues): Record<string, unknown> {
  const out: Record<string, unknown> = {};
  for (const f of fields) {
    const v = values[f.name];
    if (f.type === "toggle") { out[f.name] = v === true; continue; }
    if (f.type === "multiselect") { if (Array.isArray(v) && v.length > 0) out[f.name] = v; continue; }
    const text = typeof v === "string" ? v.trim() : "";
    if (text === "") continue;
    if (f.type === "number") out[f.name] = Number(text);
    else if (f.type === "email-list") out[f.name] = parseEmails(text).valid;
    else out[f.name] = text;
  }
  return out;
}

/** True when the answers cover everything the server needs to recommend a setup (industry, size, goals, sensitivity and region). */
export function profileReady(p: Partial<Profile>): boolean {
  return !!(p.industry && p.company_size && p.goals && p.goals.length > 0 && p.sensitivity && p.region);
}

/** Choosing `none` clears every other regime, and choosing a regime clears `none`, as the server does. */
export function toggleCompliance(current: string[], id: string): string[] {
  if (id === "none") return current.includes("none") ? [] : ["none"];
  const without = current.filter((c) => c !== "none");
  return without.includes(id) ? without.filter((c) => c !== id) : [...without, id];
}

export function toggleGoal(current: string[], id: string): string[] {
  return current.includes(id) ? current.filter((g) => g !== id) : [...current, id];
}

/** One entry of a list value: a plain string, or the name of an object (a group, a glossary term, a domain, a masked category). */
function listEntry(x: unknown): string {
  if (x !== null && typeof x === "object") {
    const o = x as Record<string, unknown>;
    for (const k of ["name", "term", "category", "label", "id"]) if (typeof o[k] === "string" && o[k]) return o[k] as string;
    return "item";
  }
  return String(x);
}

/** A preset value as text for the diff: the server's own text when it sent one, otherwise a plain rendering. */
export function showValue(text: string | undefined, value: unknown): string {
  if (text) return text;
  if (value === null || value === undefined || value === "") return "Not set";
  if (Array.isArray(value)) return value.length ? value.map(listEntry).join(", ") : "None";
  if (typeof value === "boolean") return value ? "On" : "Off";
  return String(value);
}
