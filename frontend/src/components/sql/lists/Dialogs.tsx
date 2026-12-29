// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useState, type ReactNode } from "react";
import { Sparkles, X } from "lucide-react";
import { api } from "@/app/lib";
import { Badge, Button, Dialog, Field, IconTile, Input, SkeletonText, toast } from "@/components/shell";

/** Runs an async action for a dialog: tracks busy state; a failure keeps the dialog open and is shown as a toast. */
function useAction(run: () => Promise<void>, onDone: () => void) {
  const [busy, setBusy] = useState(false);
  async function go() {
    setBusy(true);
    try { await run(); onDone(); } catch (e) { toast.error(e); setBusy(false); }
  }
  return { busy, go };
}

export function NameDialog({ title, label, initial, confirmLabel, onConfirm, onClose }: {
  title: string; label: string; initial: string; confirmLabel: string; onConfirm: (name: string) => Promise<void>; onClose: () => void;
}) {
  const [name, setName] = useState(initial);
  const { busy, go } = useAction(() => onConfirm(name.trim()), onClose);
  const valid = name.trim() !== "";
  return (
    <Dialog title={title} width={440} onClose={onClose} footer={(
      <>
        <Button onClick={onClose}>Cancel</Button>
        <Button variant="primary" onClick={go} disabled={!valid} loading={busy}>{confirmLabel}</Button>
      </>
    )}>
      <Field label={label}>
        <Input value={name} onChange={(e) => setName(e.target.value)} wrapperClassName="w-full" maxLength={200}
          onKeyDown={(e) => { if (e.key === "Enter" && valid && !busy) go(); }} />
      </Field>
    </Dialog>
  );
}

export function ConfirmDialog({ title, children, confirmLabel, onConfirm, onClose }: {
  title: string; children: ReactNode; confirmLabel: string; onConfirm: () => Promise<void>; onClose: () => void;
}) {
  const { busy, go } = useAction(onConfirm, onClose);
  return (
    <Dialog title={title} width={440} onClose={onClose} footer={(
      <>
        <Button onClick={onClose}>Cancel</Button>
        <Button variant="danger" onClick={go} loading={busy}>{confirmLabel}</Button>
      </>
    )}>
      <div>{children}</div>
    </Dialog>
  );
}

export function TagsDialog({ name, initial, suggestions, onSave, onClose }: {
  name: string; initial: string[]; suggestions: string[]; onSave: (tags: string[]) => Promise<void>; onClose: () => void;
}) {
  const [tags, setTags] = useState(initial);
  const [draft, setDraft] = useState("");
  const typed = draft.trim();
  const saved = typed && !tags.some((x) => x.toLowerCase() === typed.toLowerCase()) ? [...tags, typed] : tags;
  const { busy, go } = useAction(() => onSave(saved), onClose);

  function add(raw: string) {
    const t = raw.trim();
    if (t && !tags.some((x) => x.toLowerCase() === t.toLowerCase())) setTags([...tags, t]);
    setDraft("");
  }
  const offered = suggestions.filter((s) => !tags.some((t) => t.toLowerCase() === s.toLowerCase()) && s.toLowerCase().includes(draft.trim().toLowerCase())).slice(0, 8);

  return (
    <Dialog title="Edit query tags" description={name} width={480} onClose={onClose} footer={(
      <>
        <Button onClick={onClose}>Cancel</Button>
        <Button variant="primary" onClick={go} loading={busy}>Save</Button>
      </>
    )}>
      <Field label="Tags" hint="Press Enter or comma to add a tag. Tags help you find the query later.">
        <Input value={draft} onChange={(e) => (e.target.value.endsWith(",") ? add(e.target.value.slice(0, -1)) : setDraft(e.target.value))}
          placeholder="Add a tag" wrapperClassName="w-full" maxLength={50}
          onKeyDown={(e) => {
            if (e.key === "Enter") { e.preventDefault(); add(draft); }
            else if (e.key === "Backspace" && draft === "" && tags.length) setTags(tags.slice(0, -1));
          }} />
      </Field>
      {tags.length > 0 && (
        <div className="mt-3 flex flex-wrap gap-2" aria-label="Current tags">
          {tags.map((t) => (
            <Badge key={t} tone="info" className="max-w-full">
              <span className="truncate">{t}</span>
              <button type="button" aria-label={`Remove tag ${t}`} onClick={() => setTags(tags.filter((x) => x !== t))} className="ml-0.5 inline-flex cursor-pointer rounded-sm opacity-70 hover:opacity-100"><X size={12} /></button>
            </Badge>
          ))}
        </div>
      )}
      {offered.length > 0 && (
        <div className="mt-4">
          <div className="mb-1.5 text-[12px] font-semibold uppercase tracking-wide text-[var(--muted)]">Existing tags</div>
          <div className="flex flex-wrap gap-1.5">
            {offered.map((s) => <button key={s} type="button" onClick={() => add(s)} className="h-6 max-w-full cursor-pointer truncate rounded-full border border-[var(--control-border)] px-2.5 text-[12px] hover:border-[var(--muted)] hover:bg-[var(--hover)]">{s}</button>)}
          </div>
        </div>
      )}
    </Dialog>
  );
}

/** Asks the configured AI model to describe the saved query. Shows the real error when no model is available. */
export function SummaryDialog({ queryId, name, onClose }: { queryId: string; name: string; onClose: () => void }) {
  const [state, setState] = useState<{ summary?: string; model?: string; error?: string } | null>(null);
  useEffect(() => {
    let cancelled = false;
    api<{ summary: string; model: string }>(`/api/queries/${queryId}/summarize`, { method: "POST", quiet: true })
      .then((r) => { if (!cancelled) setState(r); })
      .catch((e: Error) => { if (!cancelled) setState({ error: e.message }); });
    return () => { cancelled = true; };
  }, [queryId]);
  return (
    <Dialog title="Summary" description={name} width={520} onClose={onClose} footer={<Button onClick={onClose}>Close</Button>}>
      {state === null && (
        <div className="flex items-start gap-3">
          <IconTile icon={<Sparkles />} hue="violet" glow />
          <div className="min-w-0 flex-1 pt-1">
            <div className="mb-2 text-[var(--muted)]">Vyx is reading the query...</div>
            <SkeletonText lines={3} />
          </div>
        </div>
      )}
      {state?.error && <div role="alert" className="rounded-lg border border-[var(--accent-6-line)] bg-[var(--err-bg)] px-3 py-2 text-[var(--err)] [overflow-wrap:anywhere]">{state.error}</div>}
      {state?.summary && (
        <div className="flex items-start gap-3">
          <IconTile icon={<Sparkles />} hue="violet" glow />
          <div className="min-w-0 flex-1">
            <p className="whitespace-pre-wrap pt-1.5 [overflow-wrap:anywhere]">{state.summary}</p>
            <p className="mt-3 text-[12px] text-[var(--muted)]">Written by Vyx with {state.model}. It can be wrong, so check it against the SQL.</p>
          </div>
        </div>
      )}
    </Dialog>
  );
}
