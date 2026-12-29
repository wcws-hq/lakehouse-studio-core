// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useRef } from "react";
import { Plus } from "lucide-react";
import { Button, EmptyState, cx } from "@/components/shell";
import { READ_ONLY_REASON, useCanChange } from "@/components/auth/session";
import type { Dir, EditorState, LayoutNode } from "@/components/editor/layoutModel";
import AlertForm from "./AlertForm";
import QueryPane from "./QueryPane";
import TabStrip from "./TabStrip";
import { isDirty } from "./tabState";

export type GroupHandlers = {
  select: (groupId: string, tabId: string) => void;
  close: (groupId: string, tabId: string) => void;
  add: (groupId: string) => void;
  rename: (tabId: string, name: string) => void;
  context: (groupId: string, tabId: string, at: { x: number; y: number }) => void;
  dropTab: (groupId: string, tabId: string, from: string, beforeId: string | null) => void;
  dropFile: (groupId: string, file: { kind: string; id: string }, beforeId: string | null) => void;
  split: (groupId: string, dir: Dir) => void;
  resize: (path: number[], sizes: number[]) => void;
  focus: (groupId: string) => void;
  alertSaved: (tabId: string, name: string) => void;
};

type Props = { state: EditorState; handlers: GroupHandlers };

function Group({ groupId, state, handlers }: { groupId: string; state: EditorState; handlers: GroupHandlers }) {
  const canChange = useCanChange();
  const g = state.groups[groupId];
  const tab = g.active ? state.tabs[g.active] : null;
  const focused = state.focused === groupId;
  return (
    <div className="flex h-full min-h-0 min-w-0 flex-col" onMouseDownCapture={() => handlers.focus(groupId)}>
      <TabStrip groupId={groupId} focused={focused} activeId={g.active}
        tabs={g.tabIds.map((id) => ({ id, name: state.tabs[id].name, kind: state.tabs[id].kind, dirty: isDirty(state.tabs[id]) }))}
        onSelect={(id) => handlers.select(groupId, id)} onClose={(id) => handlers.close(groupId, id)} onAdd={() => handlers.add(groupId)}
        onRename={handlers.rename} onContext={(id, at) => handlers.context(groupId, id, at)}
        onDropTab={(tabId, from, before) => handlers.dropTab(groupId, tabId, from, before)} onDropFile={(file, before) => handlers.dropFile(groupId, file, before)}
        onSplit={(dir) => handlers.split(groupId, dir)} />
      <div className="min-h-0 flex-1">
        {tab?.kind === "query" && <QueryPane key={groupId} tab={tab} groupId={groupId} focused={focused} />}
        {tab?.kind === "alert" && (
          <div className="h-full min-h-0 bg-[var(--bg)]">
            <AlertForm key={tab.id} embedded={{ alertId: tab.alertId, onSaved: (a) => handlers.alertSaved(tab.id, a.name), onClose: () => handlers.close(groupId, tab.id) }} />
          </div>
        )}
        {!tab && (
          <EmptyState art="data" className="h-full" title="No query open in this group" description={canChange ? "Open a saved query from the files panel, or start a new one." : "Open a saved query from the files panel."}
            action={<Button variant="primary" icon={<Plus />} disabled={!canChange} title={canChange ? undefined : READ_ONLY_REASON} onClick={() => handlers.add(groupId)}>New query</Button>} />
        )}
      </div>
    </div>
  );
}

function Divider({ dir, container, index, sizes, path, onResize }: { dir: Dir; container: React.RefObject<HTMLDivElement | null>; index: number; sizes: number[]; path: number[]; onResize: GroupHandlers["resize"] }) {
  function start(e: React.MouseEvent) {
    e.preventDefault();
    const el = container.current;
    if (!el) return;
    const box = el.getBoundingClientRect();
    const total = dir === "row" ? box.width : box.height;
    const origin = dir === "row" ? e.clientX : e.clientY;
    const pair = sizes[index] + sizes[index + 1];
    const base = sizes[index];
    const min = Math.min(0.15, pair / 3);
    const move = (ev: MouseEvent) => {
      const delta = ((dir === "row" ? ev.clientX : ev.clientY) - origin) / total;
      const first = Math.min(pair - min, Math.max(min, base + delta));
      const next = [...sizes];
      next[index] = first;
      next[index + 1] = pair - first;
      onResize(path, next);
    };
    const up = () => { window.removeEventListener("mousemove", move); window.removeEventListener("mouseup", up); };
    window.addEventListener("mousemove", move);
    window.addEventListener("mouseup", up);
  }
  return (
    <div role="separator" aria-orientation={dir === "row" ? "vertical" : "horizontal"} aria-label="Resize editor groups" onMouseDown={start}
      className={cx("relative shrink-0 bg-[var(--divider)] transition-[background-color,box-shadow] hover:bg-[var(--accent)] hover:shadow-[0_0_8px_var(--accent)]", dir === "row" ? "w-px cursor-col-resize before:absolute before:inset-y-0 before:-left-1 before:w-2.5 before:content-['']" : "h-px cursor-row-resize before:absolute before:inset-x-0 before:-top-1 before:h-2.5 before:content-['']")} />
  );
}

function Tree({ node, path, state, handlers }: { node: LayoutNode; path: number[]; state: EditorState; handlers: GroupHandlers }) {
  const ref = useRef<HTMLDivElement>(null);
  if (node.type === "leaf") return <Group groupId={node.group} state={state} handlers={handlers} />;
  return (
    <div ref={ref} className={cx("flex h-full min-h-0 w-full min-w-0", node.dir === "row" ? "flex-row" : "flex-col")}>
      {node.children.map((child, i) => (
        <div key={child.type === "leaf" ? child.group : `s${i}`} className="contents">
          {i > 0 && <Divider dir={node.dir} container={ref} index={i - 1} sizes={node.sizes} path={path} onResize={handlers.resize} />}
          <div style={{ flex: `${node.sizes[i]} 1 0%` }} className="min-h-0 min-w-0 overflow-hidden"><Tree node={child} path={[...path, i]} state={state} handlers={handlers} /></div>
        </div>
      ))}
    </div>
  );
}

/** The editor area: a tree of groups, each with its own tab strip, separated by draggable dividers. */
export default function GroupsView({ state, handlers }: Props) {
  return <Tree node={state.root} path={[]} state={state} handlers={handlers} />;
}
