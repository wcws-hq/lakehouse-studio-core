// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

/** The wire shapes of the setup companion API. Kept in step with docs/onboarding-contract.md; the server owns every list and enum in here. */

export type StepState = "not_started" | "in_progress" | "done" | "needs_input" | "skipped" | "not_applicable" | "blocked";
export type ActionKind = "apply" | "form" | "test" | "link";
export type FieldType = "text" | "multiline" | "select" | "multiselect" | "number" | "toggle" | "email-list";

export type FieldSpec = { name: string; label: string; type: FieldType; options: [string, string][]; required: boolean; default: unknown; help: string };

export type ActionSpec = {
  id: string; label: string; kind: ActionKind; href: string | null; fields: FieldSpec[]; confirm: string | null; description: string;
  allowed: boolean; external: boolean;
};

export type CheckView = { id: string; label: string; ok: boolean; detail: string };
export type DocLink = { doc: string; anchor: string; label: string };
export type Where = { route: string; target: string | null };

export type StepView = {
  id: string; phase: string; title: string; why: string; how: string[];
  state: StepState; state_detail: string; checks: CheckView[]; note: string;
  actions: ActionSpec[]; can_act: boolean; permissions: string[]; where: Where | null;
  docs: DocLink[]; learn: string[]; depends_on: string[]; blocked_by: string[];
  optional: boolean; external: boolean; minutes: number;
  skipped_reason: string | null; skipped_by: string | null; skipped_at: string | null;
  error: string | null; ask_admin_sent: boolean;
};

export type PhaseView = { id: string; number: number; title: string; summary: string; total: number; done: number; percent: number; state: "not_started" | "in_progress" | "done" };

export type Option = { id: string; label: string };
export type Options = {
  industries: Option[]; company_sizes: Option[]; team_sizes: Option[]; goals: Option[]; sensitivities: Option[]; compliance: Option[]; regions: Option[]; deployments: Option[];
};

export type Profile = {
  industry: string | null; company_size: string | null; team_size: string | null; goals: string[]; sensitivity: string | null; compliance: string[];
  region: string | null; deployment: string | null; organization: string; updated_at?: string | null; updated_by?: string | null;
};
export type ProfileInput = Partial<Omit<Profile, "updated_at" | "updated_by">> & { job_title?: string };

export type RemainingItem = { step_id: string; title: string; why: string; state: StepState; phase?: string; skipped_reason?: string | null };
export type Readiness = { score: number; remaining: RemainingItem[]; computed_at?: string };

export type SampleItem = { kind: string; name: string; href: string };

export type TourStop = { id: string; title: string; body: string; route?: string; target?: string };
export type Tour = {
  mode: "admin" | "role"; show_welcome: boolean; completed: boolean; dismissed: boolean; hints_dismissed: string[]; role: string;
  role_tour: { stops: TourStop[] } | null;
};

export type OnboardingState = {
  mode: "admin" | "role"; can_manage: boolean; read_only: boolean; disclaimer: string;
  person: { id: string; display_name: string; job_title: string; roles: string[]; theme?: string | null };
  profile: Profile | null; profile_complete: boolean; options: Options;
  phases: PhaseView[]; steps: StepView[]; hidden_steps: number; next_step: string | null;
  readiness: Readiness;
  presets: { undoable: boolean; last_applied_at: string | null; last_applied_by: string | null };
  sample: { loaded: boolean; items: SampleItem[] };
  tour: Tour;
  settings?: { invited_tour_enabled: boolean };
};

export type ActionResult = { ok: boolean; changed: boolean; message: string; data: Record<string, unknown> };
export type ActionAnswer = { result: ActionResult; step: StepView; readiness: Readiness };
export type StepAnswer = { step: StepView; readiness: Readiness };

export type PresetItemView = {
  id: string; area: string; label: string; why: string; current: unknown; recommended: unknown; current_text: string; recommended_text: string;
  applied: boolean; can_apply: boolean; reversible: boolean; external: boolean;
};
export type PresetBundle = { id: string; name: string; text: string; industry: string; sensitivity: string; compliance: string[]; notes: string[]; disclaimer: string };
export type PresetSuggestions = {
  roles: { name: string; why: string }[]; groups: { name: string; why?: string }[]; glossary: { term: string; definition: string; domain?: string }[];
  domains: (string | { name: string })[]; pii_categories: string[]; dq_rules: unknown[]; sample_dataset: { id: string; title: string } | null; integrations: { id: string; why: string }[];
};
export type PresetPreview = { bundle: PresetBundle; items: PresetItemView[]; suggestions: PresetSuggestions; undoable: boolean };
export type PresetApplyAnswer = {
  apply_id: string; replayed: boolean; applied: { id: string; label: string; from: unknown; to: unknown }[]; unchanged: string[]; skipped: { id: string; reason: string }[];
};
export type PresetUndoAnswer = { apply_id: string; undone: { id: string; label: string; to: unknown }[]; skipped: { id: string; reason: string }[] };

export type SampleAnswer = {
  loaded: boolean; changed: boolean; created?: SampleItem[]; skipped?: { kind: string; name: string; reason: string }[]; removed?: SampleItem[];
};

export type Probe = { id: string; label: string; ok: boolean; skipped: boolean; skip_kind?: "permission" | "setup" | null; detail: string; ms: number };
/** What a probe's result is called: a skipped probe says why it was skipped. */
export const probeLabel = (p: Probe): string => (p.skipped ? (p.skip_kind === "permission" ? "Needs permission" : "Not set up") : p.ok ? "Passed" : "Failed");
export type SelfTest = { ok: boolean; passed: number; failed: number; skipped: number; ran_at: string; probes: Probe[] };

export type ReadinessFull = Readiness & { by_phase: { id: string; score: number }[]; selftest: SelfTest | null };

export type SummaryStep = { id: string; title: string; state: StepState; state_detail: string; skipped_reason: string | null };
export type Summary = {
  generated_at: string; workspace: string; profile: Profile | null; readiness: ReadinessFull;
  phases: { id: string; title: string; steps: SummaryStep[] }[];
  presets: { applied: { apply_id: string; at: string; by: string; items: string[]; undone: boolean }[] };
  sample: { loaded: boolean; items?: SampleItem[] }; selftest: SelfTest | null; next: { label: string; href: string }[];
};

export type TourBody = { completed: true } | { dismissed: true } | { reopen: true } | { hint: string; dismissed: boolean } | { reset_user: string };
