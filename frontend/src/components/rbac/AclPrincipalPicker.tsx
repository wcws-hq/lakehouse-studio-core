// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Globe, User, Users } from "lucide-react";
import { DirectoryPicker } from "@/components/directory/DirectoryPicker";

/** A user, group or every signed-in person (`all`, on workspace items) as an access list stores it: the person's username (or the group's size) in `detail`. */
export type AclPrincipal = { principal_kind: "user" | "group" | "all"; principal_id: string; name: string; detail: string };

export const principalKey = (p: Pick<AclPrincipal, "principal_kind" | "principal_id">) => `${p.principal_kind}:${p.principal_id}`;

/** A name with the user, group or everyone icon in front of it. */
export function PrincipalName({ name, group, everyone }: { name: string; group?: boolean; everyone?: boolean }) {
  const Icon = everyone ? Globe : group ? Users : User;
  return <span className="flex w-fit max-w-full items-center gap-1.5 whitespace-nowrap"><Icon size={14} className="shrink-0 text-[var(--muted)]" aria-hidden /><span className="truncate">{name}</span></span>;
}

/** Type-ahead over users and groups (the directory picker: 2 or more characters, 10 matches at most) that skips the ones in `exclude` (`principalKey`). */
export function AclPrincipalPicker({ exclude, onPick, label, placeholder = "Type to find users or groups" }:
  { exclude: Set<string>; onPick: (p: AclPrincipal) => void; label: string; placeholder?: string }) {
  return (
    <DirectoryPicker kinds={["user", "group"]} label={label} placeholder={placeholder} exclude={exclude}
      onPick={(e) => onPick({ principal_kind: e.kind === "group" ? "group" : "user", principal_id: e.id, name: e.name, detail: e.username ?? "" })} />
  );
}
