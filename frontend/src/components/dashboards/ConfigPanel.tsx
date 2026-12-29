// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Copy, MoreVertical, Settings, Trash2 } from "lucide-react";
import { Button, EmptyState, IconButton, Menu, Select, TextArea } from "@/components/shell";
import FilterPanel from "./panel/FilterPanel";
import VizPanel from "./panel/VizPanel";
import { CheckRow, PANEL_INPUT, Section } from "./panel/ui";
import type { DataStates, Dataset, Widget } from "./types";

/** Right-hand panel of the editor: settings of the selected widget, or a hint with the page settings link. */
export default function ConfigPanel({ widget, datasets, states, onChange, onDuplicate, onDelete, onSettings }: {
  widget: Widget | null;
  datasets: Dataset[];
  states: DataStates;
  onChange: (patch: Partial<Widget>, coalesce?: string) => void;
  onDuplicate: () => void;
  onDelete: () => void;
  onSettings: () => void;
}) {
  return (
    <aside aria-label="Widget settings" className="flex w-[305px] shrink-0 flex-col border-l border-[var(--line)] bg-[var(--surface-1)]">
      {!widget ? (
        <>
          <div className="flex flex-1 items-center justify-center px-4"><EmptyState compact art="list" title="No widget selected" description="Select a widget on the canvas to change its data, appearance and filters." /></div>
          <div className="flex justify-end border-t border-[var(--divider)] p-3">
            <Button variant="ghost" className="text-[var(--accent-text)]" icon={<Settings />} onClick={onSettings}>Settings</Button>
          </div>
        </>
      ) : (
        <div className="min-h-0 flex-1 overflow-auto">
          <Section title="Widget" action={
            <Menu align="end" trigger={<IconButton label="Widget actions" icon={<MoreVertical />} size="sm" tooltip={false} />} items={[
              { label: "Duplicate", icon: <Copy />, onSelect: onDuplicate },
              { label: "Delete", icon: <Trash2 />, danger: true, onSelect: onDelete },
            ]} />}>
            {(widget.type === "visualization" || widget.type === "filter") && (
              <div className="flex flex-col gap-2">
                <div className="flex gap-4">
                  <CheckRow checked={widget.show_title} onChange={(v) => onChange({ show_title: v })}>Title</CheckRow>
                  <CheckRow checked={widget.show_description} onChange={(v) => onChange({ show_description: v })}>Description</CheckRow>
                </div>
                {widget.show_title && <input value={widget.title} placeholder={widget.type === "filter" ? "Filter title" : "Title"} aria-label="Title" onChange={(e) => onChange({ title: e.target.value }, `title-${widget.id}`)} className={PANEL_INPUT} />}
                {widget.show_description && <input value={widget.description} placeholder="Description" aria-label="Description" onChange={(e) => onChange({ description: e.target.value }, `desc-${widget.id}`)} className={PANEL_INPUT} />}
              </div>
            )}
          </Section>
          {widget.type === "visualization" && <VizPanel widget={widget} datasets={datasets} states={states} onChange={onChange} />}
          {widget.type === "filter" && <FilterPanel widget={widget} datasets={datasets} states={states} onChange={onChange} />}
          {widget.type === "text" && (
            <Section title="Text">
              <TextArea value={widget.text ?? ""} rows={10} aria-label="Markdown" onChange={(e) => onChange({ text: e.target.value }, `text-${widget.id}`)} className="mono" />
              <div className="mt-1 text-[12px] text-[var(--muted)]">Markdown is supported.</div>
            </Section>
          )}
          {widget.type === "image" && widget.image && (
            <Section title="Image">
              <div className="flex flex-col gap-2">
                <label className="flex flex-col gap-1 text-[12px] text-[var(--muted)]">Image URL
                  <input value={widget.image.url} placeholder="https://" onChange={(e) => onChange({ image: { ...widget.image!, url: e.target.value } }, `img-${widget.id}`)} className={PANEL_INPUT} />
                </label>
                <label className="flex flex-col gap-1 text-[12px] text-[var(--muted)]">Alt text
                  <input value={widget.image.alt} onChange={(e) => onChange({ image: { ...widget.image!, alt: e.target.value } }, `alt-${widget.id}`)} className={PANEL_INPUT} />
                </label>
                <div className="flex flex-col gap-1 text-[12px] text-[var(--muted)]">Fit
                  <Select value={widget.image.fit} onChange={(fit) => onChange({ image: { ...widget.image!, fit } })} className="w-full" options={[{ value: "contain", label: "Contain" }, { value: "cover", label: "Cover" }]} />
                </div>
              </div>
            </Section>
          )}
        </div>
      )}
    </aside>
  );
}
