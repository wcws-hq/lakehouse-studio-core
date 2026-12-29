// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import type { BadgeTone } from "@/components/shell/Badge";

export type Level = "read" | "write" | "admin";

type ScopeArea = { id: string; label: string; description: string };

export type ScopeDef = {
  id: string;
  area: string;
  level: Level;
  label: string;
  description: string;
  /** Scopes this one includes: ticking it grants them too. */
  implies: string[];
  restricted: boolean;
  executes_code: boolean;
  requires: string[];
  routes: { methods: string; path: string; needs: string[] }[];
};

type ScopePreset = { id: string; label: string; description: string; scopes: string[]; all_permissions: boolean; warning: string | null };

export type RateClass = { id: string; label: string; description: string; multiplier: number };

export type TokenPolicy = {
  enabled: boolean;
  max_lifetime_days: number;
  default_lifetime_days: number;
  allow_no_expiry: boolean;
  allow_admin_scopes: boolean;
  disable_legacy: boolean;
};

/** `GET /api/auth/scopes`. `grantable`, `policy` and `caller` are present only for a signed-in caller. */
export type ScopeCatalog = {
  version: number;
  areas: ScopeArea[];
  scopes: ScopeDef[];
  presets: ScopePreset[];
  rate_classes: RateClass[];
  expiry_presets_days: number[];
  always_allowed: string[];
  grantable?: string[];
  policy?: TokenPolicy;
  caller?: { admin: boolean };
};

export type Token = {
  id: string;
  principal_id: string;
  owner: string;
  comment: string;
  prefix: string;
  created_at: string;
  created_by: string;
  expires_at: string | null;
  last_used_at: string | null;
  last_used_ip: string | null;
  expired: boolean;
  /** As chosen; `["*"]` for all permissions. */
  scopes: string[];
  /** Implied scopes expanded; `["*"]` for all permissions. */
  effective_scopes: string[];
  preset: string | null;
  legacy: boolean;
  all_permissions: boolean;
  risk: Level;
  ip_allowlist: string[];
  environments: string[];
  rate_class: string;
};

export type NewToken = Token & { token: string };

export type PreviewResult = {
  effective_scopes: string[];
  permissions: string[];
  not_grantable: { scope: string; reason: string }[];
  risk: Level;
  warnings: string[];
};

export const LEVEL_TONE: Record<Level, BadgeTone> = { read: "ok", write: "warn", admin: "err" };
export const LEVEL_LABEL: Record<Level, string> = { read: "Read", write: "Write", admin: "Admin" };
const LEVEL_RANK: Record<Level, number> = { read: 0, write: 1, admin: 2 };

export const PREVIEW_PATH = "/api/settings/tokens/preview";
export const SCOPES_PATH = "/api/auth/scopes";
export const POLICY_PATH = "/api/settings/token-policy";
/** The longest token name the API accepts (TokenCreate.comment). */
export const TOKEN_NAME_MAX = 200;

export function indexScopes(catalog: ScopeCatalog): Map<string, ScopeDef> {
  return new Map(catalog.scopes.map((s) => [s.id, s]));
}

/** The ids plus everything they imply, followed transitively. */
export function expandScopes(ids: Iterable<string>, byId: Map<string, ScopeDef>): Set<string> {
  const out = new Set<string>();
  const stack = [...ids];
  while (stack.length) {
    const id = stack.pop() as string;
    if (out.has(id)) continue;
    out.add(id);
    for (const next of byId.get(id)?.implies ?? []) stack.push(next);
  }
  return out;
}

/** Drops every id that another id in the list already implies, so the list holds only what the user would have to tick. */
export function dropImplied(ids: string[], byId: Map<string, ScopeDef>): string[] {
  const implied = new Set<string>();
  for (const id of ids) for (const next of expandScopes(byId.get(id)?.implies ?? [], byId)) implied.add(next);
  return ids.filter((id) => !implied.has(id));
}

export function highestLevel(ids: Iterable<string>, byId: Map<string, ScopeDef>): Level {
  let top: Level = "read";
  for (const id of ids) {
    const level = byId.get(id)?.level;
    if (level && LEVEL_RANK[level] > LEVEL_RANK[top]) top = level;
  }
  return top;
}

export function sameSet(a: Iterable<string>, b: Iterable<string>): boolean {
  const x = new Set(a);
  const y = new Set(b);
  return x.size === y.size && [...x].every((v) => y.has(v));
}

export function scopeLabel(id: string, byId: Map<string, ScopeDef>): string {
  return id === "*" ? "All permissions" : byId.get(id)?.label ?? id;
}

const MINUTE = 60_000;
const HOUR = 60 * MINUTE;
const DAY = 24 * HOUR;

/** "3 days ago" or "in 12 days". */
export function relativeTime(iso: string, now = Date.now()): string {
  const diff = new Date(iso).getTime() - now;
  const span = Math.abs(diff);
  const plural = (n: number, unit: string) => `${n} ${unit}${n === 1 ? "" : "s"}`;
  let text: string;
  if (span < MINUTE) return "just now";
  if (span < HOUR) text = plural(Math.round(span / MINUTE), "minute");
  else if (span < DAY) text = plural(Math.round(span / HOUR), "hour");
  else text = plural(Math.round(span / DAY), "day");
  return diff < 0 ? `${text} ago` : `in ${text}`;
}

const EXPIRING_SOON_DAYS = 7;

type ExpiryState = "never" | "expired" | "soon" | "ok";

export function expiryState(t: Pick<Token, "expires_at" | "expired">, now = Date.now()): ExpiryState {
  if (t.expired) return "expired";
  if (!t.expires_at) return "never";
  return new Date(t.expires_at).getTime() - now <= EXPIRING_SOON_DAYS * DAY ? "soon" : "ok";
}

/** Whole days left before the token expires; `null` when it never does. */
export function daysLeft(t: Pick<Token, "expires_at">, now = Date.now()): number | null {
  return t.expires_at ? Math.max(0, Math.ceil((new Date(t.expires_at).getTime() - now) / DAY)) : null;
}

/** One entry per line or comma separated, trimmed, without blanks or duplicates. */
export function parseList(text: string): string[] {
  return [...new Set(text.split(/[\n,]/).map((v) => v.trim()).filter(Boolean))];
}

/** A loose shape check for an IP address or CIDR range; the server has the final say. */
function looksLikeCidr(value: string): boolean {
  const [addr, mask, extra] = value.split("/");
  if (extra !== undefined || !addr) return false;
  if (addr.includes(":")) {
    return /^[0-9a-fA-F:.]+$/.test(addr) && (mask === undefined || (/^\d{1,3}$/.test(mask) && Number(mask) <= 128));
  }
  const octets = addr.split(".");
  return octets.length === 4 && octets.every((o) => /^\d{1,3}$/.test(o) && Number(o) <= 255) && (mask === undefined || (/^\d{1,2}$/.test(mask) && Number(mask) <= 32));
}

/** Entries of the text that are not IP addresses or CIDR ranges. */
export function badAddresses(text: string): string[] {
  return parseList(text).filter((v) => !looksLikeCidr(v));
}

/** What the user picked in the create and rotate dialogs. `presetId` is the preset the ticked scopes still match, else `custom`. */
export type ScopeChoice = { presetId: string; selected: string[]; includeAdmin: boolean };

export const ALL_PRESET = "all";
const CUSTOM_PRESET = "custom";

/** Why administrator access cannot be switched on, or null when it can. */
function adminBlockedReason(catalog: ScopeCatalog, policy: TokenPolicy): string | null {
  if (!catalog.caller?.admin) return "Only administrators can give a token administrator access.";
  if (!policy.allow_admin_scopes) return "The token policy does not allow administrator access.";
  return null;
}

type GrantRules = {
  adminReason: string | null;
  adminOk: boolean;
  /** Why a scope cannot be ticked, or null when it can. */
  reason: (scope: ScopeDef) => string | null;
  allowed: (id: string) => boolean;
};

/** Which scopes the signed-in user may put on a token, given the administrator tick. */
export function grantRules(catalog: ScopeCatalog, policy: TokenPolicy, byId: Map<string, ScopeDef>, includeAdmin: boolean): GrantRules {
  const adminReason = adminBlockedReason(catalog, policy);
  const adminOk = adminReason === null && includeAdmin;
  const grantable = catalog.grantable ? new Set(catalog.grantable) : null;
  const reason = (scope: ScopeDef): string | null => {
    if (grantable && !grantable.has(scope.id)) return "Your account cannot grant this permission.";
    if (scope.level === "admin" && !adminOk) return adminReason ?? "Tick Include administrator access to allow this.";
    return null;
  };
  return { adminReason, adminOk, reason, allowed: (id) => { const s = byId.get(id); return s !== undefined && reason(s) === null; } };
}

/** The scopes a preset yields for this caller: those the caller may tick, with implied ones folded away. */
function presetSelection(preset: ScopePreset, rules: GrantRules, byId: Map<string, ScopeDef>): string[] {
  return dropImplied(preset.scopes.filter((id) => rules.allowed(id)), byId);
}

/** The choice after applying a preset. Custom keeps whatever is ticked. */
export function applyPreset(choice: ScopeChoice, preset: ScopePreset, rules: GrantRules, byId: Map<string, ScopeDef>): ScopeChoice {
  if (preset.id === CUSTOM_PRESET) return { ...choice, presetId: CUSTOM_PRESET };
  return { ...choice, presetId: preset.id, selected: preset.all_permissions ? [] : presetSelection(preset, rules, byId) };
}

/** The choice with `presetId` set to the preset its scopes still match, or Custom once the user has changed them. */
export function settleChoice(choice: ScopeChoice, catalog: ScopeCatalog, rules: GrantRules, byId: Map<string, ScopeDef>): ScopeChoice {
  const preset = catalog.presets.find((p) => p.id === choice.presetId);
  let presetId = CUSTOM_PRESET;
  if (preset?.all_permissions) presetId = rules.adminOk ? preset.id : CUSTOM_PRESET;
  else if (preset && preset.id !== CUSTOM_PRESET && sameSet(expandScopes(choice.selected, byId), expandScopes(presetSelection(preset, rules, byId), byId))) presetId = preset.id;
  return { ...choice, presetId };
}

/** The first choice shown in a dialog: the Read-only preset, or Custom when the catalog has none. */
export function startingChoice(catalog: ScopeCatalog, policy: TokenPolicy, byId: Map<string, ScopeDef>): ScopeChoice {
  const rules = grantRules(catalog, policy, byId, false);
  const base: ScopeChoice = { presetId: CUSTOM_PRESET, selected: [], includeAdmin: false };
  const preset = catalog.presets.find((p) => p.id === "readonly");
  return preset ? applyPreset(base, preset, rules, byId) : base;
}

/** The permission part of a create or rotate request body. */
export function scopeBody(choice: ScopeChoice) {
  const all = choice.presetId === ALL_PRESET;
  return {
    preset: choice.presetId === CUSTOM_PRESET ? null : choice.presetId,
    scopes: all ? [] : choice.selected,
    all_permissions: all,
    allow_admin_scopes: choice.includeAdmin,
  };
}
