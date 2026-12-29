// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { Gavel, ListChecks, Plus } from "lucide-react";
import { Badge, Button, EmptyState, Menu, toast, type MenuEntry } from "@/components/shell";
import { Toggle } from "@/components/admin/ui";
import type { ConfigCtx } from "../ConfigEditorFrame";
import { useLatest } from "../api";
import { newRule } from "../starters";
import type { Policy, PolicyRule } from "../types";
import { Card } from "../ui";
import { ActionsEditor } from "./ActionsEditor";
import { PolicyEnvProvider, usePolicyEnv } from "./env";
import { ExpressionReference } from "./ExpressionReference";
import { useKeys } from "./hooks";
import { LlmDecisionCard } from "./LlmDecisionCard";
import { moveItem, nextKey, uniqueRuleId } from "./model";
import { RULE_SNIPPETS } from "./templates";
import { RuleCard, ruleIdProblem, ruleProblems, type RuleDrag } from "./RuleCard";

/** The visual editor of a decision policy: ordered rules, the default actions, the evaluation mode and the model decision. */
export function PolicyEditor({ ctx }: { ctx: ConfigCtx<Policy> }) {
  return (
    <PolicyEnvProvider readOnly={ctx.readOnly}>
      <PolicyEditorBody ctx={ctx} />
    </PolicyEnvProvider>
  );
}

function PolicyEditorBody({ ctx }: { ctx: ConfigCtx<Policy> }) {
  const { body, setBody, readOnly } = ctx;
  const { queues } = usePolicyEnv();
  const rules = body.rules;
  const [keys, setKeys] = useKeys(rules.length);
  const [open, setOpen] = useState<Record<string, boolean>>({});
  const [drag, setDrag] = useState<{ from: number; over: number | null } | null>(null);
  const [focusKey, setFocusKey] = useState<string | null>(null);

  const queueName = (id: string) => queues.data?.find((q) => q.id === id)?.name ?? id;
  const isOpen = (key: string) => open[key] ?? rules.length <= 3;

  const patchRule = (i: number, next: PolicyRule) => setBody((b) => ({ ...b, rules: b.rules.map((r, j) => (j === i ? next : r)) }));
  const move = (from: number, to: number, viaKeyboard: boolean) => {
    if (to < 0 || to >= rules.length || to === from) return;
    setKeys(moveItem(keys, from, to));
    setBody((b) => ({ ...b, rules: moveItem(b.rules, from, to) }));
    if (viaKeyboard) setFocusKey(keys[from]);
  };
  const insertRule = useLatest((rule: PolicyRule, at: number) => {
    const key = nextKey("r");
    setKeys([...keys.slice(0, at), key, ...keys.slice(at)]);
    setBody((b) => ({ ...b, rules: [...b.rules.slice(0, at), rule, ...b.rules.slice(at)] }));
    setOpen((o) => ({ ...o, [key]: true }));
  });
  const removeRule = (i: number) => {
    const removed = rules[i];
    setKeys(keys.filter((_, j) => j !== i));
    setBody((b) => ({ ...b, rules: b.rules.filter((_, j) => j !== i) }));
    toast.info(`Removed rule ${removed.name || removed.id}`, { action: { label: "Undo", onClick: () => insertRule(removed, i) } });
  };
  const duplicate = (i: number) => {
    const rule = structuredClone(rules[i]);
    insertRule({ ...rule, id: uniqueRuleId(rules, `${rule.id}-copy`), name: rule.name ? `${rule.name} (copy)` : "" }, i + 1);
  };

  const dragFor = (i: number): RuleDrag => ({
    dragging: drag?.from === i,
    over: drag !== null && drag.over === i && drag.from !== i,
    onDragStart: (e) => {
      e.dataTransfer.effectAllowed = "move";
      e.dataTransfer.setData("text/plain", String(i));
      const card = e.currentTarget.closest("section");
      if (card) e.dataTransfer.setDragImage(card, 16, 16);
      setDrag({ from: i, over: null });
    },
    onDragOver: (e) => {
      if (!drag) return;
      e.preventDefault();
      e.dataTransfer.dropEffect = "move";
      if (drag.over !== i) setDrag({ ...drag, over: i });
    },
    onDrop: (e) => {
      e.preventDefault();
      if (drag && drag.from !== i) move(drag.from, i, false);
      setDrag(null);
    },
    onDragEnd: () => setDrag(null),
  });

  const addItems: MenuEntry[] = [
    { label: "Blank rule", description: "An empty condition to write yourself.", onSelect: () => insertRule(newRule(uniqueRuleId(rules, "rule")), rules.length) },
    { type: "separator" },
    { type: "label", label: "Ready made rules" },
    ...RULE_SNIPPETS.map((s) => ({ label: s.label, description: s.description, onSelect: () => insertRule({ ...s.rule(), id: uniqueRuleId(rules, s.id) }, rules.length) })),
  ];
  const addMenu = (
    <Menu align="end" disabled={readOnly} width={320} trigger={<Button variant="primary" icon={<Plus />} disabled={readOnly}>Add rule</Button>} items={addItems} />
  );
  const enabled = rules.filter((r) => r.enabled).length;

  return (
    <div className="flex flex-col gap-5">
      <div className="flex flex-wrap items-center gap-2">
        <p className="min-w-0 flex-1 basis-[300px] text-[var(--muted)]">
          Rules are checked from top to bottom. A rule fires when its condition is true; its actions then apply. Drag a rule by its grip, or press Alt with the arrow keys on it, to change the order.
        </p>
        <ExpressionReference />
        {addMenu}
      </div>

      <section aria-label="Rules" className="flex flex-col gap-3">
        <div className="flex items-center gap-2">
          <h2 className="text-[14px] font-semibold">Rules</h2>
          <Badge>{rules.length}</Badge>
          {rules.length > 0 && <span className="text-[12px] text-[var(--muted)]">{enabled} enabled</span>}
        </div>
        {rules.length === 0 ? (
          <div className="rounded-xl border border-dashed border-[var(--line-strong)]">
            <EmptyState compact icon={<ListChecks className="size-10 text-[var(--muted)]" />} title="No rules yet"
              description="Without rules every document gets the default actions below. Add a rule to decide by label, confidence, fields or personal data."
              action={readOnly ? undefined : addMenu} />
          </div>
        ) : (
          rules.map((rule, i) => (
            <RuleCard key={keys[i]} rule={rule} index={i} total={rules.length} modelId={keys[i]} open={isOpen(keys[i])} drag={dragFor(i)} focusHandle={focusKey === keys[i]} onFocused={() => setFocusKey(null)} queueName={queueName}
              idProblem={ruleIdProblem(rule.id, rules.filter((_, j) => j !== i).map((r) => r.id))} problems={ruleProblems(ctx.errors, rule.id)}
              onToggleOpen={() => setOpen((o) => ({ ...o, [keys[i]]: !isOpen(keys[i]) }))}
              onChange={(next) => patchRule(i, next)} onMove={(to, viaKeyboard) => move(i, to, viaKeyboard)} onDuplicate={() => duplicate(i)} onDelete={() => removeRule(i)} />
          ))
        )}
      </section>

      <Card title="Evaluation" icon={<Gavel />} hue="amber" hint="How the rules combine.">
        <div className="flex items-start gap-3">
          <Toggle checked={body.first_match} disabled={readOnly} label="Stop at the first rule that fires" onChange={(first_match) => setBody((b) => ({ ...b, first_match }))} />
          <p className="min-w-0 flex-1 text-[var(--muted)]">
            <span className="font-medium text-[var(--text)]">Stop at the first rule that fires.</span>{" "}
            On is the same as turning on Stop on every rule. Off, every rule whose condition is true fires, in order, until one marked Stop.
          </p>
        </div>
      </Card>

      <Card title="Default actions" icon={<ListChecks />} hue="blue" hint="Applied when no rule fires.">
        <ActionsEditor label="Default actions" actions={body.default} empty="No default actions. A document that no rule fires for ends without a decision."
          onChange={(next) => setBody((b) => ({ ...b, default: next }))} />
        {ctx.errors.some((e) => e.startsWith("default[")) && (
          <ul role="alert" className="mt-2 list-disc pl-5 text-[12px] text-[var(--err)]">{ctx.errors.filter((e) => e.startsWith("default[")).map((e) => <li key={e}>{e}</li>)}</ul>
        )}
      </Card>

      <LlmDecisionCard llm={body.llm} onChange={(next) => setBody((b) => ({ ...b, llm: next }))} />
    </div>
  );
}
