// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

/** `text` with every occurrence of one of `terms` (lower case, as the search API returns them) marked. */
export function Highlight({ text, terms }: { text: string; terms: string[] }) {
  if (terms.length === 0) return <>{text}</>;
  const pattern = new RegExp("(" + [...terms].sort((a, b) => b.length - a.length).map((t) => t.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join("|") + ")", "gi");
  return <>{text.split(pattern).map((part, i) => (i % 2 === 1 ? <mark key={i} className="rounded-sm bg-[var(--accent-5-bg)] px-0.5 text-inherit shadow-[inset_0_-1px_0_var(--accent-5-line)]">{part}</mark> : part))}</>;
}
