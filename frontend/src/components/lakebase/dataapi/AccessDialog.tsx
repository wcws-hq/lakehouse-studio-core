// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useRef, useState } from "react";
import { api } from "@/app/lib";
import { Check } from "@/components/admin/ui";
import Notice from "@/components/compute/Notice";
import { Button, Dialog, toast } from "@/components/shell";
import { FUNCTION_PRIVILEGES, TABLE_PRIVILEGES, type ApiObject, type GrantRole } from "./types";

/** Choose which roles may do what with one table, view or function through the Data API, then save. The server makes the privileges exactly this list. */
export default function AccessDialog({ lbRef, object, roles, onClose, onSaved }:
  { lbRef: string; object: ApiObject; roles: GrantRole[]; onClose: () => void; onSaved: () => void }) {
  const vocabulary: readonly string[] = object.kind === "function" ? FUNCTION_PRIVILEGES : TABLE_PRIVILEGES;
  const [picked, setPicked] = useState<Record<string, string[]>>(() => {
    if (object.granted && Object.keys(object.grants).length > 0) return object.grants;
    return {};
  });
  const [busy, setBusy] = useState(false);
  const inflight = useRef(false);
  const label = object.kind === "function" ? `${object.name}(${object.signature})` : object.name;
  const total = roles.reduce((n, r) => n + (picked[r.pg_role] ?? []).filter((p) => vocabulary.includes(p)).length, 0);

  const toggle = (role: string, privilege: string, on: boolean) => {
    const have = picked[role] ?? [];
    setPicked({ ...picked, [role]: on ? [...have, privilege] : have.filter((p) => p !== privilege) });
  };
  const setColumn = (privilege: string, on: boolean) =>
    setPicked(Object.fromEntries(roles.map((r) => {
      const rest = (picked[r.pg_role] ?? []).filter((p) => p !== privilege);
      return [r.pg_role, on ? [...rest, privilege] : rest];
    })));

  const save = async () => {
    if (inflight.current || total === 0) return;
    inflight.current = true;
    setBusy(true);
    try {
      const grants = roles.map((r) => ({ role: r.pg_role, privileges: (picked[r.pg_role] ?? []).filter((p) => vocabulary.includes(p)) })).filter((g) => g.privileges.length > 0);
      await api(`/api/lakebase/${lbRef}/data-api/objects`, {
        method: "PUT",
        body: JSON.stringify({ schema: object.schema, name: object.name, kind: object.kind, signature: object.signature, enabled: true, grants }),
      });
      toast.success(`${label} is available through the Data API`);
      onSaved();
      onClose();
    } catch (e) {
      toast.error(e);
      inflight.current = false;
      setBusy(false);
    }
  };

  return (
    <Dialog title={`Data API access to ${label}`} width={620} onClose={onClose} description={`${object.schema}.${object.name}`}
      footer={<><Button onClick={onClose} disabled={busy}>Cancel</Button><Button variant="primary" loading={busy} disabled={total === 0} onClick={save}>Save access</Button></>}>
      <div className="flex flex-col gap-3">
        <p className="text-[var(--muted)]">
          People reach this {object.kind} as the database role of their workspace role. Tick what each role may do. Anything left unticked is refused by PostgreSQL itself.
        </p>
        {object.kind === "table" && !object.rls && <Notice tone="warn">Row-level security is off for this table, so every role you tick sees every row. Add policies with the shield button in the table list after saving.</Notice>}
        <div className="overflow-x-auto rounded-lg border border-[var(--line)]">
          <table className="w-full border-collapse text-[13px]">
            <thead>
              <tr className="border-b border-[var(--line)] text-left text-[12px] text-[var(--muted)]">
                <th className="px-3 py-2 font-semibold">Workspace role</th>
                {vocabulary.map((p) => {
                  const all = roles.length > 0 && roles.every((r) => (picked[r.pg_role] ?? []).includes(p));
                  return (
                    <th key={p} className="px-3 py-2 font-semibold">
                      <div>{p.charAt(0) + p.slice(1).toLowerCase()}</div>
                      <button type="button" onClick={() => setColumn(p, !all)} className="cursor-pointer text-[11px] font-normal text-[var(--link)] hover:underline">{all ? "Clear all" : "Tick all"}</button>
                    </th>
                  );
                })}
              </tr>
            </thead>
            <tbody>
              {roles.map((r) => (
                <tr key={r.pg_role} className="border-b border-[var(--divider)] last:border-0">
                  <td className="px-3 py-2"><div>{r.name}</div><div className="mono text-[11px] text-[var(--muted)]">{r.pg_role}</div></td>
                  {vocabulary.map((p) => (
                    <td key={p} className="px-3 py-2">
                      <Check checked={(picked[r.pg_role] ?? []).includes(p)} onChange={(on) => toggle(r.pg_role, p, on)}><span className="sr-only">{`${r.name} ${p.toLowerCase()}`}</span></Check>
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        {object.kind !== "function" && <p className="text-[12px] text-[var(--muted)]">Roles that cannot change workspace data (Viewer and similar) are also refused writes before the request reaches PostgreSQL.</p>}
        {total === 0 && <p className="text-[12px] text-[var(--err)]">Tick at least one privilege, or turn the object off instead.</p>}
      </div>
    </Dialog>
  );
}
