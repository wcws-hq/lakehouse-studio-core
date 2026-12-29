// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { ChevronDown, ChevronUp, Eye, EyeOff, ListChecks, Pencil, Plus, Trash2 } from "lucide-react";
import { useState } from "react";
import { api } from "@/app/lib";
import { Badge, Button, IconButton, cx, toast } from "@/components/shell";
import { SectionBody, sectionData } from "./Sections";
import SectionDialog from "./SectionDialog";
import type { Domain, HomeData, Layout, Section } from "./types";

const LEGEND = (s: Section) => (s.required ? "Required section" : s.kind === "custom" ? "Custom section" : "Default section");

function AddSection({ onClick }: { onClick: () => void }) {
  return (
    <div className="relative my-4 flex h-8 items-center justify-center">
      <div className="absolute inset-x-0 top-1/2 border-t border-dashed border-[var(--control-border)]" />
      <button type="button" onClick={onClick} className="relative flex cursor-pointer items-center gap-1 rounded-full border border-[var(--accent-line)] bg-[var(--bg)] px-3 py-0.5 text-[13px] text-[var(--accent-text)] hover:bg-[var(--accent-bg)]"><Plus size={14} />Add section</button>
    </div>
  );
}

/** Section editor: reorder, hide, add and remove sections, then save a draft or publish. */
export default function EditSections({ initial, hasDraft, home, domains, onExit, onSaved }: {
  initial: Layout; hasDraft: boolean; home: HomeData; domains: Domain[]; onExit: () => void; onSaved: () => void;
}) {
  const [sections, setSections] = useState<Section[]>(initial.sections);
  const [dirty, setDirty] = useState(false);
  const [draftSaved, setDraftSaved] = useState(hasDraft);
  const [dialog, setDialog] = useState<{ index: number; section?: Section } | null>(null);
  const [busy, setBusy] = useState<"draft" | "publish" | null>(null);

  const change = (next: Section[]) => { setSections(next); setDirty(true); };
  const move = (i: number, d: -1 | 1) => { const n = [...sections]; [n[i], n[i + d]] = [n[i + d], n[i]]; change(n); };
  const patch = (i: number, p: Partial<Section>) => change(sections.map((s, j) => (j === i ? { ...s, ...p } : s)));

  async function save(kind: "draft" | "publish") {
    setBusy(kind);
    try {
      if (kind === "draft") { await api("/api/discover/layout/draft", { method: "PUT", body: JSON.stringify({ sections }) }); setDirty(false); setDraftSaved(true); toast.success("Draft saved"); }
      else { await api("/api/discover/layout/publish", { method: "POST", body: JSON.stringify({ sections }) }); toast.success("Discover page published"); onSaved(); }
    } catch (e) { toast.error(e); } finally { setBusy(null); }
  }

  return (
    <div className="h-full overflow-auto px-6 pb-8">
      <div className="mx-auto max-w-[1136px]">
        <div className="sticky top-0 z-20 flex min-h-[72px] items-center justify-between gap-4 border-b border-[var(--divider)] bg-[var(--bg)] pt-4 pb-3">
          <div className="min-w-0">
            <h1 className="truncate text-[22px] font-semibold leading-7 tracking-[-0.02em]">Edit Discover page</h1>
            <p className="truncate text-[13px] text-[var(--muted)]">Reorder, hide and add sections, then publish for everyone.</p>
          </div>
          <div className="flex shrink-0 gap-2">
            <Button onClick={onExit}>Cancel</Button>
            <Button disabled={!dirty} loading={busy === "draft"} onClick={() => void save("draft")}>Save draft</Button>
            <Button variant="primary" disabled={!dirty && !draftSaved} loading={busy === "publish"} onClick={() => void save("publish")}>Publish</Button>
          </div>
        </div>
        <div className="pt-6">
          {sections.map((s, i) => {
            const data = s.kind === "default" ? sectionData(s, home) : (home.custom[s.id] ? sectionData(s, home) : null);
            const pending = s.kind === "custom" && !(s.id in home.custom);
            return (
              <div key={s.id}>
                {i > 0 && <AddSection onClick={() => setDialog({ index: i })} />}
                <fieldset className={cx("relative rounded-xl border border-dashed border-[var(--control-border)] px-4 pb-4 pt-2", s.hidden && "opacity-60")}>
                  <legend className="flex items-center gap-2 px-2 text-[12px] text-[var(--muted)]">{LEGEND(s)}{s.hidden && <Badge tone="warn">Hidden</Badge>}</legend>
                  <div className="absolute -top-3.5 right-4 flex items-center gap-0.5 rounded-full border border-[var(--line)] bg-[var(--surface-2)] px-1">
                    {s.kind === "custom" && <IconButton size="sm" label="Edit section" icon={<Pencil />} onClick={() => setDialog({ index: i, section: s })} />}
                    {s.kind === "custom" && <IconButton size="sm" label="Remove section" icon={<Trash2 />} onClick={() => change(sections.filter((_, j) => j !== i))} />}
                    <IconButton size="sm" label="Move section up" icon={<ChevronUp />} disabled={i === 0} onClick={() => move(i, -1)} />
                    <IconButton size="sm" label="Move section down" icon={<ChevronDown />} disabled={i === sections.length - 1} onClick={() => move(i, 1)} />
                    {!s.required && <IconButton size="sm" label={s.hidden ? "Show section" : "Hide section"} icon={s.hidden ? <Eye /> : <EyeOff />} onClick={() => patch(i, { hidden: !s.hidden })} />}
                  </div>
                  {data
                    ? <div className="pointer-events-none"><SectionBody hideViewAll section={s} data={data} home={home} onCreateDomain={() => undefined} onDismiss={() => undefined} onEditDomain={() => undefined} onDeleteDomain={() => undefined} /></div>
                    : (
                      <div>
                        <h3 className="text-[15px] font-medium leading-6">{s.title}</h3>
                        {s.subtitle && <p className="mt-1 text-[13px] text-[var(--muted)]">{s.subtitle}</p>}
                        <div className="mt-4 flex items-center justify-center gap-3 py-2 font-semibold"><ListChecks size={16} className="text-[var(--muted)]" />
                          {pending ? "Assets appear here after you publish" : "Empty sections are hidden from users"}</div>
                      </div>
                    )}
                </fieldset>
              </div>
            );
          })}
          <AddSection onClick={() => setDialog({ index: sections.length })} />
        </div>
      </div>
      {dialog && (
        <SectionDialog section={dialog.section} domains={domains} onClose={() => setDialog(null)}
          onSave={(s) => { const d = dialog; setDialog(null); if (d.section) change(sections.map((x) => (x.id === s.id ? s : x))); else change([...sections.slice(0, d.index), s, ...sections.slice(d.index)]); }} />
      )}
    </div>
  );
}
