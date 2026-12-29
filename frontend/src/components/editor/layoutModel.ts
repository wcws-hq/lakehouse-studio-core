// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import type { ParamMap, Viz } from "@/components/sql/types";
import { userKey } from "@/components/auth/userStorage";

/** A saved query open in an editor tab. Every query tab is backed by a saved query (new ones start in the creator's home folder). */
export type QueryTab = {
  kind: "query";
  id: string;
  name: string;
  statement: string;
  queryId: string;
  /** "wh:<id>" or "engine:<name>"; null until the first compute is chosen. */
  compute: string | null;
  catalog: string;
  schema: string;
  params: ParamMap;
  /** Snapshot of the last saved state, used to show unsaved changes. */
  saved: string;
  vizs: Viz[];
  /** "table" or a visualization id. */
  view: string;
};

type AlertTab = { kind: "alert"; id: string; alertId: string; name: string };
export type Tab = QueryTab | AlertTab;

type Group = { id: string; tabIds: string[]; active: string | null };
export type Dir = "row" | "column";
export type LayoutNode = { type: "leaf"; group: string } | { type: "split"; dir: Dir; children: LayoutNode[]; sizes: number[] };

export type EditorState = {
  tabs: Record<string, Tab>;
  groups: Record<string, Group>;
  root: LayoutNode;
  focused: string;
};

export const refOf = (t: Tab): { kind: "query" | "alert"; id: string } => (t.kind === "query" ? { kind: "query", id: t.queryId } : { kind: "alert", id: t.alertId });
const sameRef = (t: Tab, kind: "query" | "alert", id: string) => (t.kind === "query" ? kind === "query" && t.queryId === id : kind === "alert" && t.alertId === id);

const uid = () => crypto.randomUUID();

function emptyState(): EditorState {
  const g: Group = { id: uid(), tabIds: [], active: null };
  return { tabs: {}, groups: { [g.id]: g }, root: { type: "leaf", group: g.id }, focused: g.id };
}

function groupOrder(root: LayoutNode): string[] {
  return root.type === "leaf" ? [root.group] : root.children.flatMap(groupOrder);
}

export function findTabByRef(s: EditorState, kind: "query" | "alert", id: string): Tab | null {
  return Object.values(s.tabs).find((t) => sameRef(t, kind, id)) ?? null;
}

function groupOf(s: EditorState, tabId: string): Group | null {
  const holders = groupOrder(s.root).map((g) => s.groups[g]).filter((g) => g.tabIds.includes(tabId));
  return holders.find((g) => g.id === s.focused) ?? holders[0] ?? null;
}

export function focusedTab(s: EditorState): Tab | null {
  const g = s.groups[s.focused];
  return g?.active ? (s.tabs[g.active] ?? null) : null;
}

// ---------- layout tree ----------

function replaceLeaf(node: LayoutNode, group: string, make: (leaf: LayoutNode) => LayoutNode): LayoutNode {
  if (node.type === "leaf") return node.group === group ? make(node) : node;
  return { ...node, children: node.children.map((c) => replaceLeaf(c, group, make)) };
}

function normalize(node: LayoutNode): LayoutNode {
  if (node.type === "leaf") return node;
  const kids = node.children.map(normalize);
  const flat: LayoutNode[] = [];
  const sizes: number[] = [];
  kids.forEach((k, i) => {
    if (k.type === "split" && k.dir === node.dir) {
      k.children.forEach((c, j) => { flat.push(c); sizes.push(node.sizes[i] * k.sizes[j]); });
    } else { flat.push(k); sizes.push(node.sizes[i]); }
  });
  const total = sizes.reduce((a, b) => a + b, 0) || 1;
  return flat.length === 1 ? flat[0] : { ...node, children: flat, sizes: sizes.map((x) => x / total) };
}

function removeLeaf(node: LayoutNode, group: string): LayoutNode | null {
  if (node.type === "leaf") return node.group === group ? null : node;
  const kept: LayoutNode[] = [];
  const sizes: number[] = [];
  node.children.forEach((c, i) => {
    const r = removeLeaf(c, group);
    if (r) { kept.push(r); sizes.push(node.sizes[i]); }
  });
  if (kept.length === 0) return null;
  const total = sizes.reduce((a, b) => a + b, 0) || 1;
  return normalize({ ...node, children: kept, sizes: sizes.map((x) => x / total) });
}

/** Puts a new group after `group` in direction `dir`, splitting the group's area in half. */
function insertAfter(root: LayoutNode, group: string, newGroup: string, dir: Dir): LayoutNode {
  const next = replaceLeaf(root, group, (leaf) => ({ type: "split", dir, children: [leaf, { type: "leaf", group: newGroup }], sizes: [0.5, 0.5] }));
  return normalize(next);
}

export function setSizes(root: LayoutNode, path: number[], sizes: number[]): LayoutNode {
  if (path.length === 0) return root.type === "split" ? { ...root, sizes } : root;
  if (root.type !== "split") return root;
  const [i, ...rest] = path;
  return { ...root, children: root.children.map((c, k) => (k === i ? setSizes(c, rest, sizes) : c)) };
}

// ---------- tab operations ----------

function dropEmptyGroup(s: EditorState, groupId: string): EditorState {
  const g = s.groups[groupId];
  if (!g || g.tabIds.length > 0 || Object.keys(s.groups).length <= 1) return s;
  const root = removeLeaf(s.root, groupId);
  if (!root) return s;
  const groups = { ...s.groups };
  delete groups[groupId];
  const order = groupOrder(s.root);
  const idx = order.indexOf(groupId);
  const focused = s.focused === groupId ? (order[idx + 1] ?? order[idx - 1]) : s.focused;
  return { ...s, groups, root, focused };
}

function prune(s: EditorState): EditorState {
  const held = new Set(Object.values(s.groups).flatMap((g) => g.tabIds));
  const tabs = Object.fromEntries(Object.entries(s.tabs).filter(([id]) => held.has(id)));
  return Object.keys(tabs).length === Object.keys(s.tabs).length ? s : { ...s, tabs };
}

export function focusGroup(s: EditorState, groupId: string): EditorState {
  return s.focused === groupId || !s.groups[groupId] ? s : { ...s, focused: groupId };
}

export function activate(s: EditorState, groupId: string, tabId: string): EditorState {
  const g = s.groups[groupId];
  if (!g || !g.tabIds.includes(tabId)) return s;
  return { ...s, focused: groupId, groups: { ...s.groups, [groupId]: { ...g, active: tabId } } };
}

/** Opens `tab` in the focused group, or just activates it when the same query/alert is already open somewhere. */
export function openTab(s: EditorState, tab: Tab, groupId = s.focused): EditorState {
  const ref = refOf(tab);
  const existing = findTabByRef(s, ref.kind, ref.id);
  if (existing) {
    const holder = s.groups[groupId]?.tabIds.includes(existing.id) ? s.groups[groupId] : groupOf(s, existing.id);
    if (holder) return activate(s, holder.id, existing.id);
    const g = s.groups[groupId];
    return { ...s, focused: g.id, groups: { ...s.groups, [g.id]: { ...g, tabIds: [...g.tabIds, existing.id], active: existing.id } } };
  }
  const g = s.groups[groupId] ?? s.groups[s.focused];
  return { ...s, focused: g.id, tabs: { ...s.tabs, [tab.id]: tab }, groups: { ...s.groups, [g.id]: { ...g, tabIds: [...g.tabIds, tab.id], active: tab.id } } };
}

function closeTab(s: EditorState, groupId: string, tabId: string): EditorState {
  const g = s.groups[groupId];
  if (!g || !g.tabIds.includes(tabId)) return s;
  const i = g.tabIds.indexOf(tabId);
  const tabIds = g.tabIds.filter((t) => t !== tabId);
  const active = g.active === tabId ? (tabIds[Math.min(i, tabIds.length - 1)] ?? null) : g.active;
  return prune(dropEmptyGroup({ ...s, groups: { ...s.groups, [groupId]: { ...g, tabIds, active } } }, groupId));
}

export function closeMany(s: EditorState, groupId: string, tabIds: string[]): EditorState {
  return tabIds.reduce((acc, id) => closeTab(acc, groupId, id), s);
}

/** Removes a query or alert from every group (it was deleted or trashed elsewhere). */
export function closeEverywhere(s: EditorState, kind: "query" | "alert", id: string): EditorState {
  const tab = findTabByRef(s, kind, id);
  if (!tab) return s;
  return Object.keys(s.groups).reduce((acc, gid) => closeTab(acc, gid, tab.id), s);
}

function reorder(s: EditorState, groupId: string, tabId: string, beforeId: string | null): EditorState {
  const g = s.groups[groupId];
  if (!g || !g.tabIds.includes(tabId) || beforeId === tabId) return s;
  const rest = g.tabIds.filter((t) => t !== tabId);
  const at = beforeId === null ? rest.length : rest.indexOf(beforeId);
  rest.splice(at < 0 ? rest.length : at, 0, tabId);
  return { ...s, groups: { ...s.groups, [groupId]: { ...g, tabIds: rest } } };
}

/** Moves a tab to another group (before `beforeId`, or at the end). */
export function moveTab(s: EditorState, tabId: string, from: string, to: string, beforeId: string | null = null): EditorState {
  if (from === to) return activate(reorder(s, to, tabId, beforeId), to, tabId);
  const src = s.groups[from], dst = s.groups[to];
  if (!src || !dst || !src.tabIds.includes(tabId)) return s;
  const srcIds = src.tabIds.filter((t) => t !== tabId);
  const srcActive = src.active === tabId ? (srcIds[Math.min(src.tabIds.indexOf(tabId), srcIds.length - 1)] ?? null) : src.active;
  const dstIds = dst.tabIds.filter((t) => t !== tabId);
  const at = beforeId === null ? dstIds.length : Math.max(0, dstIds.indexOf(beforeId));
  dstIds.splice(at, 0, tabId);
  const next: EditorState = {
    ...s, focused: to,
    groups: { ...s.groups, [from]: { ...src, tabIds: srcIds, active: srcActive }, [to]: { ...dst, tabIds: dstIds, active: tabId } },
  };
  return prune(dropEmptyGroup(next, from));
}

/** New group beside `groupId` that shows `tabId` too. With move=true the tab leaves its old group (which collapses when empty). */
export function splitTab(s: EditorState, groupId: string, tabId: string, dir: Dir, move = false): EditorState {
  if (!s.groups[groupId]?.tabIds.includes(tabId)) return s;
  const ng: Group = { id: uid(), tabIds: [tabId], active: tabId };
  const next: EditorState = { ...s, groups: { ...s.groups, [ng.id]: ng }, root: insertAfter(s.root, groupId, ng.id, dir), focused: ng.id };
  if (!move) return next;
  const g = next.groups[groupId];
  const tabIds = g.tabIds.filter((t) => t !== tabId);
  const active = g.active === tabId ? (tabIds[Math.min(g.tabIds.indexOf(tabId), tabIds.length - 1)] ?? null) : g.active;
  return prune(dropEmptyGroup({ ...next, groups: { ...next.groups, [groupId]: { ...g, tabIds, active } } }, groupId));
}

/** Moves a tab to the next group (wrapping), or splits to the right when there is only one group. */
export function moveToOtherGroup(s: EditorState, groupId: string, tabId: string): EditorState {
  const order = groupOrder(s.root);
  if (order.length < 2) return splitTab(s, groupId, tabId, "row", true);
  return moveTab(s, tabId, groupId, order[(order.indexOf(groupId) + 1) % order.length]);
}

export function patchTab(s: EditorState, id: string, patch: Partial<QueryTab> | Partial<AlertTab>): EditorState {
  const t = s.tabs[id];
  return t ? { ...s, tabs: { ...s.tabs, [id]: { ...t, ...patch } as Tab } } : s;
}

// ---------- persistence ----------

const STORE = "lakehouse.sql.workspace";

export function saveState(s: EditorState, userId: string | null): void {
  try { localStorage.setItem(userKey(STORE, userId), JSON.stringify(s)); } catch { /* storage full: tabs just are not remembered */ }
}

function validNode(n: unknown, groups: Record<string, Group>): n is LayoutNode {
  const x = n as LayoutNode | null;
  if (!x || typeof x !== "object") return false;
  if (x.type === "leaf") return !!groups[x.group];
  return x.type === "split" && (x.dir === "row" || x.dir === "column") && Array.isArray(x.children) && x.children.length > 1
    && Array.isArray(x.sizes) && x.sizes.length === x.children.length && x.children.every((c) => validNode(c, groups));
}

export function loadState(userId: string | null): EditorState {
  try {
    const raw = JSON.parse(localStorage.getItem(userKey(STORE, userId)) ?? "null") as EditorState | null;
    if (raw && raw.tabs && raw.groups && raw.root && validNode(raw.root, raw.groups) && raw.groups[raw.focused]) {
      const leaves = new Set(groupOrder(raw.root));
      const groups = Object.fromEntries(Object.entries(raw.groups).filter(([id]) => leaves.has(id)).map(([id, g]) => {
        const tabIds = g.tabIds.filter((t) => raw.tabs[t]);
        return [id, { id, tabIds, active: g.active && tabIds.includes(g.active) ? g.active : (tabIds[0] ?? null) }];
      }));
      return prune({ ...raw, groups });
    }
  } catch { /* corrupted storage: start fresh */ }
  return emptyState();
}
