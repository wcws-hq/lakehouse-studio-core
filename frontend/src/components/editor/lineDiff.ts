// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

export type DiffLine = { kind: "same" | "add" | "del"; text: string };

/** Line by line diff of `prev` against `next` (longest common subsequence of lines): kept, removed and added lines in document order. */
export function diffLines(prev: string, next: string): DiffLine[] {
  const a = prev.split("\n");
  const b = next.split("\n");
  const n = a.length, m = b.length;
  // lengths[i][j] = LCS length of a[i..] and b[j..]
  const lengths: Uint32Array[] = Array.from({ length: n + 1 }, () => new Uint32Array(m + 1));
  for (let i = n - 1; i >= 0; i--) {
    for (let j = m - 1; j >= 0; j--) {
      lengths[i][j] = a[i] === b[j] ? lengths[i + 1][j + 1] + 1 : Math.max(lengths[i + 1][j], lengths[i][j + 1]);
    }
  }
  const out: DiffLine[] = [];
  let i = 0, j = 0;
  while (i < n || j < m) {
    if (i < n && j < m && a[i] === b[j]) { out.push({ kind: "same", text: b[j] }); i++; j++; }
    else if (i < n && (j === m || lengths[i + 1][j] >= lengths[i][j + 1])) { out.push({ kind: "del", text: a[i] }); i++; }
    else { out.push({ kind: "add", text: b[j] }); j++; }
  }
  return out;
}

/** 1-based line numbers of `next` that are new or changed compared to `prev`. */
export function changedLines(prev: string, next: string): number[] {
  const out: number[] = [];
  let line = 0;
  for (const d of diffLines(prev, next)) {
    if (d.kind === "del") continue;
    line += 1;
    if (d.kind === "add") out.push(line);
  }
  return out;
}
