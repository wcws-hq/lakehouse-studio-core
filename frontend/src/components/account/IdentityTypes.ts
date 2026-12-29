// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { useEffect, useState } from "react";
import type { Role } from "@/components/admin/types";
import { useFetch } from "@/components/admin/ui";

export type Ref = { id: string; name: string };

export type WorkspaceAccess = { slug: string; name: string; roles: string[] };

/** A user or service principal as the account API returns it. */
export type AccountPrincipal = {
  id: string;
  kind: "user" | "service_principal";
  username: string;
  display_name: string;
  active: boolean;
  created_at: string;
  groups: Ref[];
  roles: Ref[];
  account_admin: boolean;
  is_owner: boolean;
  workspaces: WorkspaceAccess[];
  has_password: boolean;
  mfa_enabled: boolean;
};

export type IdentityOptions = { roles: Role[]; groups: Ref[]; workspaces: { slug: string; name: string }[] };

export type PrincipalKind = AccountPrincipal["kind"];

export const KIND_COPY = {
  user: { path: "users", title: "Users", noun: "user", add: "Add user", idLabel: "Email", idHint: "Must look like name@domain.", search: "Search users" },
  service_principal: { path: "service-principals", title: "Service principals", noun: "service principal", add: "Add service principal", idLabel: "Name", idHint: "A unique name for the automation that will use this identity.", search: "Search service principals" },
} as const;

export const accountHref = (kind: PrincipalKind, id: string) => `/account/${KIND_COPY[kind].path}/${id}`;

/** Roles, groups and workspaces to choose from. */
export function useIdentityOptions() {
  return useFetch<IdentityOptions>("/api/account/identity/options");
}

/** `value` after it has stopped changing for `ms`: keeps a search box from querying on every key. */
export function useDebounced<T>(value: T, ms = 250): T {
  const [out, setOut] = useState(value);
  useEffect(() => {
    const id = setTimeout(() => setOut(value), ms);
    return () => clearTimeout(id);
  }, [value, ms]);
  return out;
}
