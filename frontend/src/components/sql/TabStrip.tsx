// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useRef, useState } from "react";
import { Bell, Columns2, FileCode, Plus, Rows2, SquareSplitHorizontal, X } from "lucide-react";
import { IconButton, IconTile, Menu, cx } from "@/components/shell";
import { READ_ONLY_REASON, useCanChange } from "@/components/auth/session";
import type { Dir } from "@/components/editor/layoutModel";

type StripTab = { id: string; name: string; kind: "query" | "alert"; dirty: boolean };
const TAB_MIME = "application/x-lakehouse-tab";
const FILE_MIME = "application/x-lakehouse-file";

type Props = {
  groupId: string;
  tabs: StripTab[];
  activeId: string | null;
  focused: boolean;
  onSelect: (id: string) => void;
  onClose: (id: string) => void;
  onAdd: () => void;
  onRename: (id: string, name: string) => void;
  onContext: (id: string, at: { x: number; y: number }) => void;
  onDropTab: (tabId: string, fromGroup: string, beforeId: string | null) => void;
  onDropFile: (file: { kind: string; id: string }, beforeId: string | null) => void;
  onSplit: (dir: Dir) => void;
};

/** One group's tabs: select, drag to reorder or to another group, rename by double click, close (X or middle click), new, split. */
export default function TabStrip({ groupId, tabs, activeId, focused, onSelect, onClose, onAdd, onRename, onContext, onDropTab, onDropFile, onSplit }: Props) {
  const canChange = useCanChange();
  const [renaming, setRenaming] = useState<string | null>(null);
  const [over, setOver] = useState<string | "end" | null>(null);
  const activeRef = useRef<HTMLDivElement>(null);
  useEffect(() => { activeRef.current?.scrollIntoView({ block: "nearest", inline: "nearest" }); }, [activeId, tabs.length]);

  const accepts = (e: React.DragEvent) => e.dataTransfer.types.includes(TAB_MIME) || e.dataTransfer.types.includes(FILE_MIME);

  function drop(e: React.DragEvent, beforeId: string | null) {
    if (!accepts(e)) return;
    e.preventDefault();
    e.stopPropagation();
    setOver(null);
    const tab = e.dataTransfer.getData(TAB_MIME);
    if (tab) {
      const { tabId, from } = JSON.parse(tab) as { tabId: string; from: string };
      onDropTab(tabId, from, beforeId);
      return;
    }
    const file = e.dataTransfer.getData(FILE_MIME);
    if (file) onDropFile(JSON.parse(file) as { kind: string; id: string }, beforeId);
  }

  return (
    <div className="flex h-10 shrink-0 items-stretch border-b border-[var(--divider)] bg-[var(--shell)]" data-group-strip={groupId}>
      <div role="tablist" aria-label="Open editors" className="flex min-w-0 items-stretch overflow-x-auto [scrollbar-width:none]"
        onDragOver={(e) => { if (accepts(e)) { e.preventDefault(); setOver("end"); } }} onDragLeave={() => setOver(null)} onDrop={(e) => drop(e, null)}>
        {tabs.map((t) => {
          const active = t.id === activeId;
          return (
            <div key={t.id} ref={active ? activeRef : undefined} role="tab" aria-selected={active} tabIndex={0} draggable={renaming !== t.id}
              onClick={() => onSelect(t.id)} onKeyDown={(e) => { if (e.key === "Enter") onSelect(t.id); }}
              onAuxClick={(e) => { if (e.button === 1) { e.preventDefault(); onClose(t.id); } }}
              onMouseDown={(e) => { if (e.button === 1) e.preventDefault(); }}
              onContextMenu={(e) => { e.preventDefault(); onContext(t.id, { x: e.clientX, y: e.clientY }); }}
              onDragStart={(e) => { e.dataTransfer.setData(TAB_MIME, JSON.stringify({ tabId: t.id, from: groupId })); e.dataTransfer.effectAllowed = "move"; }}
              onDragOver={(e) => { if (accepts(e)) { e.preventDefault(); e.stopPropagation(); setOver(t.id); } }}
              onDrop={(e) => drop(e, t.id)}
              className={cx("group relative flex w-[230px] min-w-[140px] shrink cursor-pointer items-center gap-2 border-r border-[var(--divider)] px-3 text-[13px] outline-none before:absolute before:inset-x-0 before:top-0 before:h-0.5 before:transition-opacity focus-visible:bg-[var(--hover)]",
                active
                  ? cx("bg-[var(--bg)] text-[var(--text)]", focused ? "before:bg-[image:var(--grad-primary)] before:opacity-100 before:shadow-[0_0_10px_var(--accent)]" : "before:bg-[var(--control-border)] before:opacity-100")
                  : "text-[var(--muted)] before:opacity-0 hover:bg-[var(--hover)] hover:text-[var(--text)]",
                over === t.id && "shadow-[inset_2px_0_0_var(--accent)]")}>
              <IconTile icon={t.kind === "alert" ? <Bell /> : <FileCode />} hue={t.kind === "alert" ? "amber" : "cyan"} size="xs" />
              {renaming === t.id ? (
                <input autoFocus defaultValue={t.name} aria-label="Name" maxLength={200} onClick={(e) => e.stopPropagation()}
                  onFocus={(e) => e.currentTarget.select()}
                  onBlur={(e) => { setRenaming(null); onRename(t.id, e.target.value); }}
                  onKeyDown={(e) => { if (e.key === "Enter") e.currentTarget.blur(); if (e.key === "Escape") { setRenaming(null); } }}
                  className="h-6 min-w-0 flex-1 rounded border border-[var(--accent)] bg-[var(--surface-2)] px-1.5 text-[var(--text)] shadow-[0_0_0_3px_var(--ring)] outline-none" />
              ) : (
                <span onDoubleClick={() => setRenaming(t.id)} title={`${t.name} (double click to rename)`} className="min-w-0 flex-1 truncate">{t.name}</span>
              )}
              <span className="relative grid size-5 shrink-0 place-items-center" title={t.dirty ? "Unsaved changes" : undefined}>
                {t.dirty && <span className="pointer-events-none absolute size-2 rounded-full bg-[var(--accent)] shadow-[0_0_8px_var(--accent)] group-hover:opacity-0 group-focus-within:opacity-0" />}
                <button type="button" aria-label={`Close ${t.name}`} onClick={(e) => { e.stopPropagation(); onClose(t.id); }}
                  className={cx("grid size-5 place-items-center rounded text-[var(--muted)] hover:bg-[var(--selected)] hover:text-[var(--text)]",
                    t.dirty ? "opacity-0 group-hover:opacity-100 focus:opacity-100" : !active && "opacity-0 group-hover:opacity-100 focus:opacity-100")}><X size={14} /></button>
              </span>
            </div>
          );
        })}
        <div className={cx("flex shrink-0 items-center px-1.5", over === "end" && "shadow-[inset_2px_0_0_var(--accent)]")}>
          <IconButton label="New query" icon={<Plus />} size="sm" onClick={onAdd} disabled={!canChange} title={canChange ? undefined : READ_ONLY_REASON} />
        </div>
      </div>
      <div className="ml-auto flex shrink-0 items-center px-1.5">
        <Menu align="end" items={[
          { label: "Split right", icon: <Columns2 />, onSelect: () => onSplit("row"), disabled: activeId === null },
          { label: "Split down", icon: <Rows2 />, onSelect: () => onSplit("column"), disabled: activeId === null },
        ]} trigger={<IconButton label="Split view" icon={<SquareSplitHorizontal />} size="sm" />} />
      </div>
    </div>
  );
}
