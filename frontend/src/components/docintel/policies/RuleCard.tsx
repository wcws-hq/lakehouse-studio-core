// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useRef, type DragEvent, type KeyboardEvent } from "react";
import { ArrowDown, ArrowUp, Check, ChevronDown, ChevronRight, Copy, GripVertical, Trash2 } from "lucide-react";
import { Badge, Field, IconButton, Input, cx } from "@/components/shell";
import { Toggle } from "@/components/admin/ui";
import type { PolicyRule } from "../types";
import { ActionsEditor } from "./ActionsEditor";
import { usePolicyEnv } from "./env";
import { ExpressionEditor } from "./ExpressionEditor";
import { useExpressionCheck, type ExprStatus } from "./hooks";
import { describeActions, isValidRuleId } from "./model";

/** The one word verdict on an expression, shown on the rule card and next to the condition. */
function ExprStatusBadge({ status }: { status: ExprStatus }) {
  switch (status.state) {
    case "empty": return <Badge tone="warn">Condition needed</Badge>;
    case "checking": return <Badge tone="neutral">Checking</Badge>;
    case "ok": return <Badge tone="ok" icon={<Check />}>Valid</Badge>;
    case "error": return <Badge tone="err">Invalid</Badge>;
  }
}

export type RuleDrag = {
  dragging: boolean;
  over: boolean;
  onDragStart: (e: DragEvent<HTMLElement>) => void;
  onDragOver: (e: DragEvent<HTMLElement>) => void;
  onDrop: (e: DragEvent<HTMLElement>) => void;
  onDragEnd: () => void;
};

/**
 * One rule of a policy: a header with the enabled switch, name, one line summary and expression status, and (opened) the id, name, description,
 * condition editor, stop switch and actions. The grip drags the card; Alt with the arrow keys moves it from the keyboard.
 */
export function RuleCard({ rule, index, total, modelId, open, onToggleOpen, onChange, onMove, onDuplicate, onDelete, idProblem, problems, drag, focusHandle, onFocused, queueName }: {
  rule: PolicyRule;
  index: number;
  total: number;
  modelId: string;
  open: boolean;
  onToggleOpen: () => void;
  onChange: (next: PolicyRule) => void;
  /** `viaKeyboard` asks the parent to keep focus on the grip of the moved card. */
  onMove: (to: number, viaKeyboard: boolean) => void;
  onDuplicate: () => void;
  onDelete: () => void;
  idProblem: string | null;
  /** What the server's validation says about this rule's actions (the condition has its own status). */
  problems: string[];
  drag: RuleDrag;
  focusHandle: boolean;
  /** Called once the grip has taken focus, so the parent can drop the request. */
  onFocused: () => void;
  queueName: (id: string) => string;
}) {
  const { readOnly, source } = usePolicyEnv();
  const status = useExpressionCheck(rule.when);
  const grip = useRef<HTMLButtonElement>(null);
  useEffect(() => { if (focusHandle) { grip.current?.focus(); onFocused(); } }, [focusHandle, index, onFocused]);

  const title = rule.name || rule.id || `Rule ${index + 1}`;
  const summary = `When ${rule.when.trim() ? rule.when.trim().replace(/\s+/g, " ") : "(no condition yet)"}, ${describeActions(rule.then, queueName)}${rule.stop ? ", then stop" : ""}`;
  const problem = status.state === "error" && status.line !== null && status.column !== null ? { message: status.message, line: status.line, column: status.column } : null;
  const invalid = status.state === "error" || idProblem !== null || problems.length > 0;

  const gripKeys = (e: KeyboardEvent) => {
    if (readOnly) return;
    if (e.altKey && e.key === "ArrowUp" && index > 0) { e.preventDefault(); onMove(index - 1, true); }
    else if (e.altKey && e.key === "ArrowDown" && index < total - 1) { e.preventDefault(); onMove(index + 1, true); }
  };

  return (
    <section aria-label={`Rule ${index + 1}: ${title}`} onDragOver={drag.onDragOver} onDrop={drag.onDrop}
      className={cx("min-w-0 rounded-xl border bg-[var(--surface-1)] shadow-[var(--shadow-card)] transition-[border-color,opacity]",
        drag.over ? "border-[var(--accent)]" : invalid ? "border-[var(--err)]" : "border-[var(--line)]", drag.dragging && "opacity-50", !rule.enabled && "bg-[var(--surface-2)]")}>
      <header className="flex flex-wrap items-center gap-2 px-3 py-2.5">
        <button ref={grip} type="button" draggable={!readOnly} disabled={readOnly} onDragStart={drag.onDragStart} onDragEnd={drag.onDragEnd} onKeyDown={gripKeys}
          aria-label={`Reorder rule ${index + 1}. Drag it, or press Alt with Arrow Up or Arrow Down.`}
          className="flex size-6 shrink-0 cursor-grab items-center justify-center rounded text-[var(--muted)] hover:bg-[var(--hover)] hover:text-[var(--text)] active:cursor-grabbing disabled:cursor-default disabled:opacity-40">
          <GripVertical size={16} />
        </button>
        <span className="w-5 shrink-0 text-center text-[12px] tabular-nums text-[var(--muted)]">{index + 1}</span>
        <button type="button" aria-expanded={open} onClick={onToggleOpen} className="flex min-w-0 flex-1 basis-[220px] cursor-pointer items-center gap-2 rounded text-left">
          {open ? <ChevronDown size={16} className="shrink-0 text-[var(--muted)]" /> : <ChevronRight size={16} className="shrink-0 text-[var(--muted)]" />}
          <span className="min-w-0 flex-1">
            <span className={cx("flex items-center gap-2 font-medium", !rule.enabled && "text-[var(--muted)]")}>
              <span className="truncate">{title}</span>
              {rule.name && rule.id && <span className="shrink-0 font-mono text-[12px] font-normal text-[var(--muted)]">{rule.id}</span>}
            </span>
            <span className="block truncate text-[12px] text-[var(--muted)]" title={summary}>{summary}</span>
          </span>
        </button>
        <ExprStatusBadge status={status} />
        {problems.length > 0 && <Badge tone="err">Needs attention</Badge>}
        {!rule.enabled && <Badge>Disabled</Badge>}
        <Toggle checked={rule.enabled} disabled={readOnly} label={`Rule ${index + 1} enabled`} onChange={(v) => onChange({ ...rule, enabled: v })} />
        {!readOnly && (
          <span className="flex items-center">
            <IconButton size="sm" label="Move rule up" icon={<ArrowUp />} disabled={index === 0} onClick={() => onMove(index - 1, false)} />
            <IconButton size="sm" label="Move rule down" icon={<ArrowDown />} disabled={index === total - 1} onClick={() => onMove(index + 1, false)} />
            <IconButton size="sm" label="Duplicate rule" icon={<Copy />} onClick={onDuplicate} />
            <IconButton size="sm" label="Delete rule" icon={<Trash2 />} onClick={onDelete} />
          </span>
        )}
      </header>
      {open && (
        <div className="flex flex-col gap-4 border-t border-[var(--divider)] px-4 py-4">
          <div className="grid gap-3 md:grid-cols-[minmax(160px,1fr)_minmax(200px,1.4fr)]">
            <Field label="Rule id" error={idProblem ?? undefined} hint={idProblem ? undefined : "Shown in results and traces."}>
              <Input value={rule.id} invalid={idProblem !== null} disabled={readOnly} spellCheck={false} className="font-mono" onChange={(e) => onChange({ ...rule, id: e.target.value })} />
            </Field>
            <Field label="Name"><Input value={rule.name} disabled={readOnly} placeholder="What the rule does, in a few words" onChange={(e) => onChange({ ...rule, name: e.target.value })} /></Field>
          </div>
          <Field label="Description"><Input value={rule.description} disabled={readOnly} placeholder="Optional: why the rule exists" onChange={(e) => onChange({ ...rule, description: e.target.value })} /></Field>

          <div className="flex flex-col gap-1.5">
            <div className="flex items-center gap-2">
              <span className="font-medium">Condition</span>
              <ExprStatusBadge status={status} />
              <span className="text-[12px] text-[var(--muted)]">The rule fires when this is true. Press Ctrl+Space for suggestions.</span>
            </div>
            <ExpressionEditor modelId={modelId} value={rule.when} readOnly={readOnly} label={`Condition of rule ${index + 1}`} placeholder="confidence >= 0.9 and len(missing) == 0" source={source}
              problem={problem} invalid={status.state === "error"} onChange={(when) => onChange({ ...rule, when })} />
            {status.state === "error" && (
              <p role="alert" className="text-[12px] text-[var(--err)]">{status.message}{status.hint && !status.message.includes(status.hint) ? <span className="text-[var(--muted)]"> {status.hint}</span> : null}</p>
            )}
            {status.state === "ok" && (status.variables.length > 0 || status.functions.length > 0) && (
              <p className="text-[12px] text-[var(--muted)]">Reads {[...status.variables, ...status.functions.map((f) => `${f}()`)].join(", ")}.</p>
            )}
          </div>

          <div className="flex items-center gap-3">
            <Toggle checked={rule.stop} disabled={readOnly} label={`Rule ${index + 1} stops later rules`} onChange={(v) => onChange({ ...rule, stop: v })} />
            <span>Stop here when this rule fires. Later rules are not evaluated.</span>
          </div>

          <div className="flex flex-col gap-2">
            <span className="font-medium">Then</span>
            <ActionsEditor label={`Actions of rule ${index + 1}`} actions={rule.then} empty="This rule fires without doing anything. Add an action." onChange={(then) => onChange({ ...rule, then })} />
            {problems.length > 0 && <ul role="alert" className="list-disc pl-5 text-[12px] text-[var(--err)]">{problems.map((p) => <li key={p}>{p}</li>)}</ul>}
          </div>
        </div>
      )}
    </section>
  );
}

/** The message under a rule id that cannot be saved, or null. `others` are the ids of the other rules. */
export function ruleIdProblem(id: string, others: string[]): string | null {
  if (!id) return "A rule needs an id.";
  if (!isValidRuleId(id)) return "Use letters, digits, dot, dash or underscore, up to 64 characters.";
  if (others.includes(id)) return "Another rule already uses this id.";
  return null;
}

/** The server's validation messages about the actions of one rule ("rules.<id>.then[0].queue: ..."), without the path prefix. The condition is reported by its own check. */
export function ruleProblems(errors: string[], ruleId: string): string[] {
  const prefix = `rules.${ruleId}.`;
  return errors.filter((e) => e.startsWith(prefix) && !e.startsWith(`${prefix}when`)).map((e) => e.slice(prefix.length));
}
