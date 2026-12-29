// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

export type PrincipalKind = "user" | "group" | "role";
export type ScopeKind = "everyone" | PrincipalKind;

type PrincipalItem = { id: string; name: string; detail: string; username?: string };
type Principals = { users: PrincipalItem[]; groups: PrincipalItem[]; roles: PrincipalItem[] };

type ActionMeta = { id: string; resource: string; label: string };
type AttrMeta = { name: string; type: string; help: string };
type RuleKindMeta = { id: string; label: string; actions: string[] };
export type Meta = {
  actions: ActionMeta[];
  attributes: AttrMeta[];
  sizes: { name: string; rank: number }[];
  rule_kinds: RuleKindMeta[];
  usd_per_dbu_hour: number;
  baseline_id: string;
  principals: Principals;
};

type Assignment = { kind: PrincipalKind; id: string; name: string };

/** A rule as the backend stores it in `form.rules` and accepts it in `rules`. */
export type FormRule = {
  kind: string;
  values?: unknown[];
  principal?: { kind: string; name?: string };
  actions?: string[];
  message?: string;
};

export type Policy = {
  id: string;
  name: string;
  description: string;
  cedar: string;
  form: { rules: FormRule[] } | null;
  enabled: boolean;
  builtin: boolean;
  created_by: string;
  created_at: string;
  updated_at: string;
  assignments: Assignment[];
  rules: { effect: "permit" | "forbid"; rule: string; message: string | null }[];
};

type TraceRow = {
  policy_id: string;
  policy: string;
  rule: string;
  effect: "permit" | "forbid";
  message: string | null;
  text: string;
  matched: boolean;
  assigned: boolean;
  error: string | null;
};

export type EvalResult = {
  allowed: boolean;
  message: string | null;
  trace: TraceRow[];
  errors: string[];
  principal: { username: string; groups: string[]; roles: string[]; admin: boolean };
};

export const SCOPE_LABEL: Record<ScopeKind, string> = { everyone: "Everyone", group: "Group", role: "Role", user: "User" };
