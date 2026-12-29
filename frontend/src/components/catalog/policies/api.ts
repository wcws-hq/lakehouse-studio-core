// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { api } from "@/app/lib";
import { getEngine, type Tag } from "../api";

export type { Tag };

/** Governance API call; the engine selected in the catalog is attached so policies resolve against the same engine. */
export function pol<T>(path: string, init?: RequestInit): Promise<T> {
  const e = getEngine();
  const url = e ? `${path}${path.includes("?") ? "&" : "?"}engine=${encodeURIComponent(e)}` : path;
  return api<T>(`/api/policies${url}`, init);
}

export function polSend<T>(method: string, path: string, body?: unknown): Promise<T> {
  return pol<T>(path, { method, body: body === undefined ? undefined : JSON.stringify(body) });
}

/** Bodies that carry the engine themselves (create and update) so the server probes the same engine. */
export function withEngine<B extends object>(body: B): B & { engine: string | null } {
  return { ...body, engine: getEngine() };
}

export type Condition = { mode: "apply_to" | "exempt"; groups: string[]; roles: string[]; users: string[]; admins_exempt: boolean };
export type MaskSpec = { kind: string; text?: string; keep_first?: number; keep_last?: number; sql?: string };

export type RowFilter = {
  id: string; name: string; fqn: string; predicate: string; description: string; condition: Condition; enabled: boolean;
  created_by: string; created_at: string; updated_at: string;
};
export type ColumnMask = {
  id: string; name: string; target: "column" | "tag"; fqn: string; column: string; tag_key: string; tag_value: string; mask: MaskSpec;
  condition: Condition; description: string; enabled: boolean; created_by: string; created_at: string; matching_columns?: string[];
};
export type GovernedTag = { key: string; description: string; allowed_values: string[] | null };
export type PrincipalOption = { id: string; name: string; detail: string; username?: string };
export type Principals = { users: PrincipalOption[]; groups: PrincipalOption[]; roles: PrincipalOption[] };

export type TablePolicies = {
  fqn: string;
  columns: { name: string; type: string; tags: Tag[] }[];
  table_tags: Tag[];
  row_filters: RowFilter[];
  column_masks: ColumnMask[];
  tag_masks: (ColumnMask & { matching_columns: string[] })[];
  mask_kinds: { id: string; label: string }[];
  governed_tags: GovernedTag[];
  principals: Principals;
};

export function describeCondition(c: Condition): string {
  const parts = [...c.groups.map((g) => `group ${g}`), ...c.roles.map((r) => `role ${r}`), ...c.users];
  const who = parts.length ? parts.join(", ") : "nobody";
  const base = c.mode === "apply_to" ? `Only ${who}` : parts.length ? `Everyone except ${who}` : "Everyone";
  return c.admins_exempt ? `${base} (admins exempt)` : base;
}

export function describeMask(m: MaskSpec): string {
  if (m.kind === "partial") return `Partial: keep first ${m.keep_first ?? 1}, last ${m.keep_last ?? 0}`;
  if (m.kind === "redact") return `Fixed text "${m.text ?? "****"}"`;
  if (m.kind === "custom") return `Custom: ${m.sql ?? ""}`;
  return { hash: "MD5 hash", email: "Email: first letter and domain", nullify: "NULL" }[m.kind] ?? m.kind;
}
