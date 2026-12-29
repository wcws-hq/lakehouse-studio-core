// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { ArrowRight, Check, ChevronDown, ChevronRight, Lock, Undo2 } from "lucide-react";
import { api } from "@/app/lib";
import { Badge } from "@/components/shell/Badge";
import { Button } from "@/components/shell/Button";
import { Skeleton } from "@/components/shell/Skeleton";
import { cx } from "@/components/shell/cx";
import { ErrorBanner, errorMessage } from "@/components/workspace/ui";
import { newKey, showValue } from "./model";
import { useOnboarding } from "./OnboardingProvider";
import type { PresetApplyAnswer, PresetPreview, PresetSuggestions, PresetUndoAnswer } from "./types";

type Outcome =
  | { kind: "applied"; answer: PresetApplyAnswer }
  | { kind: "undone"; answer: PresetUndoAnswer };

const SUGGESTION_TITLES: { key: keyof PresetSuggestions; title: string }[] = [
  { key: "roles", title: "Roles to create" }, { key: "groups", title: "Groups to create" }, { key: "glossary", title: "Glossary terms to seed" },
  { key: "domains", title: "Domains" }, { key: "pii_categories", title: "Personal data to scan for" }, { key: "integrations", title: "Integrations worth connecting" },
];

function suggestionLines(s: PresetSuggestions, key: keyof PresetSuggestions): string[] {
  const v = s[key];
  if (!Array.isArray(v)) return [];
  return v.map((x): string => {
    if (typeof x === "string") return x;
    if (x && typeof x === "object") {
      const o = x as Record<string, unknown>;
      const head = String(o.name ?? o.term ?? o.id ?? "");
      const tail = String(o.why ?? o.definition ?? "");
      return tail ? `${head}: ${tail}` : head;
    }
    return String(x);
  }).filter(Boolean);
}

function Suggestions({ s }: { s: PresetSuggestions }) {
  const [open, setOpen] = useState(false);
  const groups = SUGGESTION_TITLES.map((g) => ({ ...g, lines: suggestionLines(s, g.key) })).filter((g) => g.lines.length > 0);
  if (groups.length === 0 && !s.sample_dataset) return null;
  return (
    <div className="rounded-lg border border-[var(--line)] bg-[var(--surface-1)]">
      <button type="button" aria-expanded={open} onClick={() => setOpen((o) => !o)}
        className="flex w-full cursor-pointer items-center gap-2 px-3 py-2.5 text-left font-medium hover:bg-[var(--hover)]">
        {open ? <ChevronDown size={16} aria-hidden /> : <ChevronRight size={16} aria-hidden />}
        Also worth doing
        <span className="ml-auto text-[12px] font-normal text-[var(--muted)]">Guidance only, Apply does not change these</span>
      </button>
      {open && (
        <div className="grid gap-4 border-t border-[var(--divider)] p-3 sm:grid-cols-2">
          {s.sample_dataset && (
            <div>
              <div className="text-[12px] font-semibold uppercase tracking-[0.06em] text-[var(--faint)]">Sample dataset</div>
              <p className="mt-1 text-[var(--muted)]">{s.sample_dataset.title}</p>
            </div>
          )}
          {groups.map((g) => (
            <div key={g.key}>
              <div className="text-[12px] font-semibold uppercase tracking-[0.06em] text-[var(--faint)]">{g.title}</div>
              <ul className="mt-1 list-disc space-y-0.5 pl-4 text-[var(--muted)]">{g.lines.slice(0, 8).map((l) => <li key={l}>{l}</li>)}</ul>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

/**
 * The recommended setup for an industry, as a preview diff (what is set now against what is recommended), applied only when you press
 * Apply recommended and undone with Undo. `values` previews a profile that is not saved yet (the welcome flow); without it the saved profile is used.
 */
export function PresetPanel({ values, onChanged }: { values?: { industry: string; sensitivity: string; compliance: string[] }; onChanged?: () => void }) {
  const { state, reload } = useOnboarding();
  const [preview, setPreview] = useState<PresetPreview | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [picked, setPicked] = useState<Set<string>>(new Set());
  const [busy, setBusy] = useState<"apply" | "undo" | null>(null);
  const [outcome, setOutcome] = useState<Outcome | null>(null);
  const [nonce, setNonce] = useState(0);
  const [notesOpen, setNotesOpen] = useState(false);
  const key = useRef(newKey());
  const refused = useRef(new Set<string>()); // items the last apply skipped with a reason (a second factor that would lock the caller out): they stay unticked, so Apply does not offer them again
  const [wording, setWording] = useState<Record<string, { now: string; rec: string }>>({}); // how each item read when it was applied, so the result says "12 hours" and not "12"
  const canManage = state?.can_manage ?? false;
  const readOnly = state?.read_only ?? false;

  const query = useMemo(() => {
    if (!values) return "";
    const q = new URLSearchParams({ industry: values.industry, sensitivity: values.sensitivity, compliance: values.compliance.join(",") });
    return `?${q}`;
  }, [values]);

  useEffect(() => {
    let live = true;
    api<PresetPreview>(`/api/onboarding/presets${query}`)
      .then((p) => {
        if (!live) return;
        setPreview(p);
        setError(null);
        setPicked(new Set(p.items.filter((i) => !i.applied && i.can_apply && !i.external && !refused.current.has(i.id)).map((i) => i.id))); // items that reach outside this machine are opt-in
      })
      .catch((e) => { if (live) setError(errorMessage(e)); });
    return () => { live = false; };
  }, [query, nonce]);

  const refresh = useCallback(() => { setNonce((n) => n + 1); void reload(); onChanged?.(); }, [reload, onChanged]);

  if (error && !preview) return <ErrorBanner message={error} onRetry={() => { setError(null); setNonce((n) => n + 1); }} />;
  if (!preview) {
    return (
      <div role="status" aria-label="Loading the recommended setup" className="flex flex-col gap-3">
        <Skeleton className="h-16 w-full rounded-lg" />
        {[0, 1, 2, 3].map((i) => <Skeleton key={i} className="h-14 w-full rounded-lg" />)}
      </div>
    );
  }

  const differing = preview.items.filter((i) => !i.applied);
  const selectable = differing.filter((i) => i.can_apply);
  const chosen = selectable.filter((i) => picked.has(i.id));

  const toggle = (id: string) => setPicked((p) => { const n = new Set(p); if (n.has(id)) n.delete(id); else n.add(id); return n; });

  const apply = async () => {
    if (busy || chosen.length === 0) return;
    setBusy("apply");
    try {
      const answer = await api<PresetApplyAnswer>("/api/onboarding/presets/apply", {
        method: "POST",
        body: JSON.stringify({
          items: chosen.map((i) => i.id), idempotency_key: key.current,
          ...(values ? { industry: values.industry, sensitivity: values.sensitivity, compliance: values.compliance } : {}),
        }),
      });
      key.current = newKey();
      refused.current = new Set(answer.skipped.map((s) => s.id));
      setWording(Object.fromEntries(preview.items.filter((i) => !i.applied).map((i) => [i.id, { now: i.current_text, rec: i.recommended_text }])));
      setOutcome({ kind: "applied", answer });
      refresh();
    } catch { /* api() has shown the reason; the same key is kept, so a retry cannot apply twice */ } finally { setBusy(null); }
  };

  const undo = async (applyId?: string) => {
    if (busy) return;
    setBusy("undo");
    try {
      const answer = await api<PresetUndoAnswer>("/api/onboarding/presets/undo", { method: "POST", body: JSON.stringify(applyId ? { apply_id: applyId } : {}) });
      setOutcome({ kind: "undone", answer });
      refresh();
    } catch { /* api() has shown the reason */ } finally { setBusy(null); }
  };

  const undoable = preview.undoable || (outcome?.kind === "applied" && outcome.answer.applied.length > 0);
  const labels = new Map(preview.items.map((i) => [i.id, i.label]));

  return (
    <div className="flex flex-col gap-4 text-[13px] leading-5">
      <div className="rounded-xl border border-[var(--accent-line)] bg-[var(--accent-bg)] p-3.5">
        <div className="font-semibold">{preview.bundle.name}</div>
        <p className="mt-0.5 text-[var(--muted)]">{preview.bundle.text}</p>
        {preview.bundle.notes.length > 0 && (
          <>
            <ul className="mt-2 list-disc space-y-0.5 pl-4 text-[12px] text-[var(--muted)]">{(notesOpen ? preview.bundle.notes : preview.bundle.notes.slice(0, 2)).map((n) => <li key={n}>{n}</li>)}</ul>
            {preview.bundle.notes.length > 2 && <Button size="sm" variant="link" className="mt-1.5" onClick={() => setNotesOpen((o) => !o)} aria-expanded={notesOpen}>{notesOpen ? "Show fewer notes" : `Show all ${preview.bundle.notes.length} notes`}</Button>}
          </>
        )}
      </div>

      {outcome && (
        <div role="status" className="rounded-xl border border-[var(--line-strong)] bg-[var(--surface-2)] p-3.5">
          {outcome.kind === "applied" ? (
            <>
              <div className="flex items-center gap-2 font-semibold"><Check size={16} className="text-[var(--ok)]" aria-hidden />
                {outcome.answer.applied.length === 0 ? "Nothing needed changing" : `Applied ${outcome.answer.applied.length} ${outcome.answer.applied.length === 1 ? "setting" : "settings"}`}
                {outcome.answer.replayed && <Badge>Already applied</Badge>}
              </div>
              {outcome.answer.applied.length > 0 && (
                <ul className="mt-2 space-y-1">{outcome.answer.applied.map((a) => (
                  <li key={a.id} className="text-[var(--muted)]"><span className="text-[var(--text)]">{a.label}</span>: {showValue(wording[a.id]?.now, a.from)} <ArrowRight size={12} className="inline" aria-hidden /> {showValue(wording[a.id]?.rec, a.to)}</li>
                ))}</ul>
              )}
              {outcome.answer.skipped.length > 0 && <ul className="mt-2 space-y-0.5 text-[12px] text-[var(--warn)]">{outcome.answer.skipped.map((s) => <li key={s.id}>{labels.get(s.id) ?? s.id}: {s.reason}{s.id === "security.mfa_required" && <> <Link href="/settings/user/profile#security" className="underline">Add your own second factor</Link></>}</li>)}</ul>}
            </>
          ) : (
            <>
              <div className="flex items-center gap-2 font-semibold"><Undo2 size={16} aria-hidden />{outcome.answer.undone.length === 0 ? "Nothing was restored" : `Restored ${outcome.answer.undone.length} ${outcome.answer.undone.length === 1 ? "setting" : "settings"} to what they were`}</div>
              {outcome.answer.undone.length > 0 && <ul className="mt-2 space-y-1 text-[var(--muted)]">{outcome.answer.undone.map((u) => <li key={u.id}><span className="text-[var(--text)]">{u.label}</span> is back to {showValue(wording[u.id]?.now, u.to)}</li>)}</ul>}
              {outcome.answer.skipped.length > 0 && <ul className="mt-2 space-y-0.5 text-[12px] text-[var(--warn)]">{outcome.answer.skipped.map((s) => <li key={s.id}>{labels.get(s.id) ?? s.id}: {s.reason}</li>)}</ul>}
            </>
          )}
        </div>
      )}

      {preview.items.length === 0 ? (
        <p className="text-[var(--muted)]">This bundle has no settings to change.</p>
      ) : (
        <div>
          <div className="mb-1.5 flex flex-wrap items-center gap-2">
            <h3 className="text-[14px] font-semibold">What would change</h3>
            <span className="text-[12px] text-[var(--muted)]">{differing.length === 0 ? "Everything already matches" : `${differing.length} of ${preview.items.length} differ from the recommendation`}</span>
            {selectable.length > 1 && (
              <Button size="sm" variant="ghost" className="ml-auto" onClick={() => setPicked(chosen.length === selectable.length ? new Set() : new Set(selectable.map((i) => i.id)))}>
                {chosen.length === selectable.length ? "Clear all" : "Select all"}
              </Button>
            )}
          </div>
          <ul className="divide-y divide-[var(--divider)] overflow-hidden rounded-xl border border-[var(--line)]">
            {preview.items.map((i) => {
              const selectableItem = !i.applied && i.can_apply;
              return (
                <li key={i.id} className={cx("flex gap-3 px-3 py-2.5", i.applied && "bg-[var(--surface-1)]")}>
                  <label className={cx("-m-1 mt-0 grid size-6 shrink-0 place-items-center", selectableItem && "cursor-pointer")}>
                    <input type="checkbox" aria-label={`Apply: ${i.label}`} disabled={!selectableItem} checked={selectableItem && picked.has(i.id)} onChange={() => toggle(i.id)}
                      className="size-4 accent-[var(--accent)]" />
                  </label>
                  <div className="min-w-0 flex-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="font-medium">{i.label}</span>
                      {i.applied && <Badge tone="ok" icon={<Check aria-hidden />}>Already set</Badge>}
                      {!i.can_apply && !i.applied && <Badge icon={<Lock aria-hidden />}>Needs permission</Badge>}
                      {!i.reversible && <Badge tone="warn">Cannot be undone</Badge>}
                      {i.external && <Badge tone="cyan">Needs outside input</Badge>}
                    </div>
                    {!i.applied && (
                      <div className="mt-1 flex flex-wrap items-center gap-x-2 gap-y-0.5">
                        <span className="rounded bg-[var(--err-bg)] px-1.5 text-[12px] text-[var(--err)] line-through decoration-[var(--err)]/50">{showValue(i.current_text, i.current)}</span>
                        <ArrowRight size={13} className="text-[var(--faint)]" aria-hidden />
                        <span className="rounded bg-[var(--ok-bg)] px-1.5 text-[12px] text-[var(--ok)]">{showValue(i.recommended_text, i.recommended)}</span>
                      </div>
                    )}
                    <p className="mt-1 text-[12px] text-[var(--muted)]">{i.why}</p>
                  </div>
                </li>
              );
            })}
          </ul>
        </div>
      )}

      <Suggestions s={preview.suggestions} />
      <p className="text-[12px] text-[var(--faint)]">{preview.bundle.disclaimer || state?.disclaimer}</p>

      <div className="sticky bottom-0 -mx-1 flex flex-wrap items-center gap-2 border-t border-[var(--divider)] bg-[var(--panel)] px-1 pb-1 pt-3">
        {!canManage ? (
          <span className="text-[var(--muted)]">Only an owner or admin can apply this. You can still read it.</span>
        ) : readOnly ? (
          <span className="text-[var(--muted)]">This environment is read-only, so nothing can be applied here.</span>
        ) : (
          <>
            <Button variant="primary" loading={busy === "apply"} disabled={chosen.length === 0 || busy !== null} onClick={apply}>
              {chosen.length === 0 ? "Apply recommended" : `Apply recommended (${chosen.length})`}
            </Button>
            {undoable && <Button icon={<Undo2 />} loading={busy === "undo"} disabled={busy !== null} onClick={() => undo(outcome?.kind === "applied" ? outcome.answer.apply_id : undefined)}>Undo last apply</Button>}
          </>
        )}
        {error && <span role="alert" className="text-[12px] text-[var(--err)]">{error}</span>}
      </div>
    </div>
  );
}
