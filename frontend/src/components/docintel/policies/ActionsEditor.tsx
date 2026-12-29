// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { ArrowDown, ArrowUp, Plus, Trash2 } from "lucide-react";
import { Button, IconButton, Menu, Select } from "@/components/shell";
import { ACTION_TYPES, type PolicyAction } from "../types";
import { ActionForm } from "./ActionForm";
import { usePolicyEnv } from "./env";
import { useKeys } from "./hooks";
import { ACTION_META, moveItem, newAction, nextKey } from "./model";

const TYPE_OPTIONS = ACTION_TYPES.map((t) => ({ value: t, label: ACTION_META[t].label, description: ACTION_META[t].description }));

/** An ordered list of actions: choose the type, fill its parameters, reorder, remove. `label` names the list for assistive technology. */
export function ActionsEditor({ actions, onChange, label, empty }: { actions: PolicyAction[]; onChange: (next: PolicyAction[]) => void; label: string; empty: string }) {
  const { readOnly } = usePolicyEnv();
  const [keys, setKeys] = useKeys(actions.length);
  const apply = (next: PolicyAction[], nextKeys: string[]) => { setKeys(nextKeys); onChange(next); };
  const move = (from: number, to: number) => apply(moveItem(actions, from, to), moveItem(keys, from, to));

  return (
    <div className="flex flex-col gap-2.5" role="group" aria-label={label}>
      {actions.length === 0 && <p className="text-[var(--muted)]">{empty}</p>}
      {actions.map((a, i) => (
        <div key={keys[i]} className="rounded-lg border border-[var(--line)] bg-[var(--surface-2)] p-3">
          <div className="mb-3 flex items-center gap-2">
            <span className="w-5 shrink-0 text-center text-[12px] tabular-nums text-[var(--muted)]">{i + 1}</span>
            <Select aria-label={`Action ${i + 1} type`} value={a.type} options={TYPE_OPTIONS} disabled={readOnly} className="min-w-[180px]"
              onChange={(t) => { if (t !== a.type) onChange(actions.map((x, j) => (j === i ? newAction(t) : x))); }} />
            <span className="hidden min-w-0 flex-1 truncate text-[12px] text-[var(--muted)] md:block">{ACTION_META[a.type].description}</span>
            <span className="flex-1 md:hidden" />
            {!readOnly && (
              <>
                <IconButton size="sm" label="Move action up" icon={<ArrowUp />} disabled={i === 0} onClick={() => move(i, i - 1)} />
                <IconButton size="sm" label="Move action down" icon={<ArrowDown />} disabled={i === actions.length - 1} onClick={() => move(i, i + 1)} />
                <IconButton size="sm" label="Remove action" icon={<Trash2 />} onClick={() => apply(actions.filter((_, j) => j !== i), keys.filter((_, j) => j !== i))} />
              </>
            )}
          </div>
          <ActionForm action={a} onChange={(next) => onChange(actions.map((x, j) => (j === i ? next : x)))} />
        </div>
      ))}
      {!readOnly && (
        <div>
          <Menu align="start" trigger={<Button size="sm" icon={<Plus />}>Add action</Button>}
            items={ACTION_TYPES.map((t) => ({ label: ACTION_META[t].label, description: ACTION_META[t].description, onSelect: () => apply([...actions, newAction(t)], [...keys, nextKey("a")]) }))} />
        </div>
      )}
    </div>
  );
}
