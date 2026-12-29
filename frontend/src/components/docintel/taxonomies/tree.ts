// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import type { LabelSpec } from "../types";
import { newLabel } from "../starters";

/**
 * Pure operations on the label tree of a taxonomy. A node is addressed by its index path (`[2, 0]` is the first child of the third top
 * level label); every operation returns new arrays and leaves the input untouched. The limits mirror backend/app/docintel/classify/taxonomy.py,
 * which stays the authority: these checks only give feedback while typing.
 */

export type NodePath = number[];

export const SEP = "/";
export const MAX_DEPTH = 4;
export const MAX_LEAVES = 500;
export const MAX_NAME_CHARS = 120;
export const MAX_EXAMPLE_CHARS = 600;

export const pathKey = (p: NodePath): string => p.join(".");
const isPrefix = (prefix: NodePath, of: NodePath): boolean => prefix.length <= of.length && prefix.every((v, i) => of[i] === v);

export function listAt(labels: LabelSpec[], parent: NodePath): LabelSpec[] | null {
  let list = labels;
  for (const i of parent) {
    const n = list[i];
    if (!n) return null;
    list = n.children;
  }
  return list;
}

export function getNode(labels: LabelSpec[], path: NodePath): LabelSpec | null {
  if (path.length === 0) return null;
  return listAt(labels, path.slice(0, -1))?.[path[path.length - 1]] ?? null;
}

/** The names from the top level down to the node. */
function namesOf(labels: LabelSpec[], path: NodePath): string[] {
  const out: string[] = [];
  let list = labels;
  for (const i of path) {
    const n = list[i];
    if (!n) break;
    out.push(n.name);
    list = n.children;
  }
  return out;
}

/** "finance/invoice": the label as every score, result and training example names it. */
export function fullPath(labels: LabelSpec[], path: NodePath): string {
  return namesOf(labels, path).join(SEP);
}

/** Joins the names of a node's ancestors in `nameKey` (a character that cannot be typed into a name). */
export const NAME_SEP = "\u0001";

/** Stable key of a node across edits that do not rename it (names are unique among siblings). */
export function nameKey(labels: LabelSpec[], path: NodePath): string {
  return namesOf(labels, path).join(NAME_SEP);
}

function withList(labels: LabelSpec[], parent: NodePath, fn: (list: LabelSpec[]) => LabelSpec[]): LabelSpec[] {
  if (parent.length === 0) return fn(labels);
  const [i, ...rest] = parent;
  return labels.map((n, k) => (k === i ? { ...n, children: withList(n.children, rest, fn) } : n));
}

export function updateAt(labels: LabelSpec[], path: NodePath, patch: Partial<LabelSpec>): LabelSpec[] {
  const idx = path[path.length - 1];
  return withList(labels, path.slice(0, -1), (l) => l.map((n, k) => (k === idx ? { ...n, ...patch } : n)));
}

export function insertAt(labels: LabelSpec[], parent: NodePath, index: number, node: LabelSpec): LabelSpec[] {
  return withList(labels, parent, (l) => [...l.slice(0, index), node, ...l.slice(index)]);
}

export function removeAt(labels: LabelSpec[], path: NodePath): LabelSpec[] {
  const idx = path[path.length - 1];
  return withList(labels, path.slice(0, -1), (l) => l.filter((_, k) => k !== idx));
}

/** Number of levels of a subtree: 1 for a leaf. */
function subtreeDepth(node: LabelSpec): number {
  return 1 + node.children.reduce((m, c) => Math.max(m, subtreeDepth(c)), 0);
}

export function countLeaves(node: LabelSpec): number {
  return node.children.length === 0 ? 1 : node.children.reduce((s, c) => s + countLeaves(c), 0);
}

export function leafTotal(labels: LabelSpec[]): number {
  return labels.reduce((s, n) => s + countLeaves(n), 0);
}

/** Full paths of every label that can be assigned (the leaves), in the order they are written. */
export function leafPaths(labels: LabelSpec[], prefix = ""): string[] {
  return labels.flatMap((n) => {
    const p = prefix ? `${prefix}${SEP}${n.name}` : n.name;
    return n.children.length === 0 ? [p] : leafPaths(n.children, p);
  });
}

/** A name not used by a sibling ("new_label", "new_label_2", ...). */
export function uniqueName(siblings: LabelSpec[], base: string): string {
  const taken = new Set(siblings.map((s) => s.name.toLocaleLowerCase()));
  if (!taken.has(base.toLocaleLowerCase())) return base;
  for (let i = 2; ; i++) {
    const candidate = `${base}_${i}`;
    if (!taken.has(candidate.toLocaleLowerCase())) return candidate;
  }
}

export type Moved = { labels: LabelSpec[]; path: NodePath };
export type Place = "before" | "after" | "inside";

/** Moves `from` next to (`before`, `after`) or into (`inside`, as the last child) `target`. Null when that is not allowed (into itself, too deep). */
export function moveTo(labels: LabelSpec[], from: NodePath, target: NodePath, place: Place): Moved | null {
  const node = getNode(labels, from);
  if (!node || !getNode(labels, target) || isPrefix(from, target)) return null;
  const d = from.length - 1;
  const adjusted = [...target];
  // Removing `from` shifts later siblings of the same list (and everything below them) up by one.
  if (target.length > d && isPrefix(from.slice(0, d), target) && target[d] > from[d]) adjusted[d] -= 1;
  const without = removeAt(labels, from);
  let parent: NodePath;
  let index: number;
  if (place === "inside") {
    parent = adjusted;
    index = listAt(without, adjusted)?.length ?? 0;
  } else {
    parent = adjusted.slice(0, -1);
    index = adjusted[adjusted.length - 1] + (place === "after" ? 1 : 0);
  }
  if (parent.length + subtreeDepth(node) > MAX_DEPTH) return null;
  return { labels: insertAt(without, parent, index, node), path: [...parent, index] };
}

export function moveUp(labels: LabelSpec[], p: NodePath): Moved | null {
  const i = p[p.length - 1];
  return i > 0 ? moveTo(labels, p, [...p.slice(0, -1), i - 1], "before") : null;
}

export function moveDown(labels: LabelSpec[], p: NodePath): Moved | null {
  const i = p[p.length - 1];
  const list = listAt(labels, p.slice(0, -1));
  return list && i < list.length - 1 ? moveTo(labels, p, [...p.slice(0, -1), i + 1], "after") : null;
}

/** Becomes the last child of the sibling above. */
export function indent(labels: LabelSpec[], p: NodePath): Moved | null {
  const i = p[p.length - 1];
  return i > 0 ? moveTo(labels, p, [...p.slice(0, -1), i - 1], "inside") : null;
}

/** Becomes the sibling after its parent. */
export function outdent(labels: LabelSpec[], p: NodePath): Moved | null {
  return p.length > 1 ? moveTo(labels, p, p.slice(0, -1), "after") : null;
}

// ---------------------------------------------------------------- validation

/** Problems of each node, keyed by `pathKey`. Only what can be seen while typing; the server checks the rest (aliases shared by two labels, the unknown label). */
export function collectIssues(labels: LabelSpec[]): Map<string, string[]> {
  const issues = new Map<string, string[]>();
  const add = (p: NodePath, msg: string) => { const k = pathKey(p); issues.set(k, [...(issues.get(k) ?? []), msg]); };
  const walk = (list: LabelSpec[], parent: NodePath) => {
    const byName = new Map<string, number[]>();
    list.forEach((n, i) => {
      const p = [...parent, i];
      const name = n.name;
      if (!name.trim()) add(p, "The label needs a name.");
      else {
        if (name !== name.trim()) add(p, "The name starts or ends with a space.");
        if (name.includes(SEP)) add(p, "The name contains \"/\", which separates the levels of a path. Nest the label under its parent instead.");
        if (name.length > MAX_NAME_CHARS) add(p, `The name is longer than ${MAX_NAME_CHARS} characters.`);
        const key = name.toLocaleLowerCase();
        byName.set(key, [...(byName.get(key) ?? []), i]);
      }
      if (p.length > MAX_DEPTH) add(p, `Labels can be nested ${MAX_DEPTH} levels deep at most.`);
      n.examples.forEach((e) => {
        if (!e.trim()) add(p, "An example is empty.");
        else if (e.length > MAX_EXAMPLE_CHARS) add(p, `An example has ${e.length} characters; the most allowed is ${MAX_EXAMPLE_CHARS}. Use a short, typical excerpt.`);
      });
      n.aliases.forEach((a) => { if (!a.trim()) add(p, "An alias is empty."); });
      walk(n.children, p);
    });
    byName.forEach((idx) => {
      if (idx.length > 1) idx.forEach((i) => add([...parent, i], `Another label at this level has the same name (letter case is ignored). Names must differ.`));
    });
  };
  walk(labels, []);
  return issues;
}

// ---------------------------------------------------------------- merging (CSV import)

/** Adds the labels of `incoming` to `base`: a label that already exists (same name, ignoring case) gets its missing description and new examples; others are appended. */
export function mergeLabels(base: LabelSpec[], incoming: LabelSpec[]): LabelSpec[] {
  const out = base.map((n) => ({ ...n }));
  for (const inc of incoming) {
    const at = out.findIndex((n) => n.name.toLocaleLowerCase() === inc.name.toLocaleLowerCase());
    if (at < 0) { out.push(inc); continue; }
    const cur = out[at];
    const have = new Set(cur.examples);
    out[at] = {
      ...cur,
      description: cur.description || inc.description,
      examples: [...cur.examples, ...inc.examples.filter((e) => !have.has(e))],
      children: mergeLabels(cur.children, inc.children),
    };
  }
  return out;
}

/** Inserts the label named by `names` (and the groups above it) into a tree under construction. Returns the node that was reached. */
export function ensurePath(labels: LabelSpec[], names: string[]): LabelSpec {
  let list = labels;
  let node: LabelSpec | undefined;
  for (const name of names) {
    node = list.find((n) => n.name.toLocaleLowerCase() === name.toLocaleLowerCase());
    if (!node) { node = newLabel(name); list.push(node); }
    list = node.children;
  }
  return node as LabelSpec;
}
