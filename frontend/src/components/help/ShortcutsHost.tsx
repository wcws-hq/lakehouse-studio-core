// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useRef, useState } from "react";
import { Dialog } from "@/components/shell/Dialog";
import { Button } from "@/components/shell/Button";
import { EmptyState } from "@/components/shell/EmptyState";
import { HUES, hueColor } from "@/components/shell/IconTile";
import { SearchInput } from "@/components/shell/Input";
import { cx } from "@/components/shell/cx";
import { SHORTCUT_GROUPS, keyTokens, type Shortcut } from "./shortcuts";

const OPEN_EVENT = "ls:shortcuts";

/** Opens the keyboard shortcut cheat sheet from anywhere (the Help menu uses it). */
export function openShortcuts() {
  window.dispatchEvent(new Event(OPEN_EVENT));
}

/** One key string as keycaps: `+` chords inside a step, "then" between the steps of a sequence. */
function Keys({ keys }: { keys: string }) {
  return (
    <span className="inline-flex items-center gap-1">
      {keyTokens(keys).map((step, i) => (
        <span key={i} className="inline-flex items-center gap-1">
          {i > 0 && <span className="text-[12px] text-[var(--muted)]">then</span>}
          {step.map((k, j) => (
            <kbd key={j} className="min-w-[22px] rounded-md border border-b-2 border-[var(--line-strong)] bg-[var(--surface-3)] px-1.5 text-center text-[11px] font-medium leading-[18px] text-[var(--text)] shadow-[inset_0_1px_0_var(--line)]">{k}</kbd>
          ))}
        </span>
      ))}
    </span>
  );
}

export function ShortcutRow({ s }: { s: Shortcut }) {
  return (
    <div className="flex items-start justify-between gap-4 border-b border-[var(--divider)] py-2 last:border-0">
      <span className="leading-5">{s.label}</span>
      <span className="flex shrink-0 flex-wrap justify-end gap-x-2 gap-y-1">
        {s.keys.map((k, i) => (
          <span key={k} className="inline-flex items-center gap-2">{i > 0 && <span className="text-[12px] text-[var(--muted)]">or</span>}<Keys keys={k} /></span>
        ))}
      </span>
    </div>
  );
}

/** Each group keeps its own hue however the list is filtered. */
const hueOfGroup = (id: string) => hueColor(HUES[SHORTCUT_GROUPS.findIndex((g) => g.id === id) % HUES.length]);

function ShortcutsDialog({ onClose }: { onClose: () => void }) {
  const [filter, setFilter] = useState("");
  const [current, setCurrent] = useState("");
  const pane = useRef<HTMLDivElement>(null);
  const q = filter.trim().toLowerCase();
  const groups = SHORTCUT_GROUPS
    .map((g) => ({ ...g, shortcuts: g.shortcuts.filter((s) => !q || `${g.title} ${s.label} ${s.keys.join(" ")}`.toLowerCase().includes(q)) }))
    .filter((g) => g.shortcuts.length > 0);
  const active = groups.some((g) => g.id === current) ? current : groups[0]?.id;

  /** The group whose heading is at the top of the list follows the scroll position. */
  function onScroll() {
    const el = pane.current;
    if (!el) return;
    const top = el.scrollTop + 24;
    const at = [...el.querySelectorAll<HTMLElement>("section[data-group]")].filter((s) => s.offsetTop <= top).pop();
    if (at?.dataset.group) setCurrent(at.dataset.group);
  }

  function jump(id: string) {
    const target = pane.current?.querySelector<HTMLElement>(`section[data-group="${id}"]`);
    if (target) pane.current?.scrollTo({ top: target.offsetTop, behavior: "smooth" });
    setCurrent(id);
  }

  return (
    <Dialog title="Keyboard shortcuts" width={860} onClose={onClose} footer={<Button onClick={onClose}>Close</Button>}
      description="Cmd shows as the command key on macOS and as Ctrl elsewhere. Press ? or Cmd/Ctrl+/ at any time to open this list.">
      <SearchInput value={filter} onValueChange={setFilter} placeholder="Filter shortcuts" aria-label="Filter shortcuts" wrapperClassName="mb-3 w-full" />
      {groups.length === 0 ? <EmptyState compact art="search" title="No shortcut matches" description="Try a key name or a word from the action." /> : (
        <div className="flex h-[50vh] min-h-[240px] gap-5">
          <nav aria-label="Shortcut groups" className="hidden w-[190px] shrink-0 flex-col gap-0.5 overflow-auto sm:flex">
            {groups.map((g) => (
              <button key={g.id} type="button" onClick={() => jump(g.id)} aria-current={active === g.id ? "true" : undefined}
                className={cx("flex cursor-pointer items-center gap-2 rounded-md px-2.5 py-1.5 text-left text-[13px] hover:bg-[var(--hover)]",
                  active === g.id ? "bg-[var(--nav-active)] font-medium text-[var(--text)]" : "text-[var(--muted)] hover:text-[var(--text)]")}>
                <span aria-hidden className="size-1.5 shrink-0 rounded-full" style={{ background: hueOfGroup(g.id), boxShadow: `0 0 8px ${hueOfGroup(g.id)}` }} />
                <span className="min-w-0 flex-1 truncate">{g.title}</span>
                <span className="text-[11px] tabular-nums text-[var(--faint)]">{g.shortcuts.length}</span>
              </button>
            ))}
          </nav>
          <div ref={pane} onScroll={onScroll} className="relative min-w-0 flex-1 overflow-auto pr-2">
            {groups.map((g) => (
              <section key={g.id} data-group={g.id} className="mb-5" aria-labelledby={`sc-${g.id}`}>
                <h3 id={`sc-${g.id}`} className="mb-1 flex items-center gap-2 text-[13px] font-semibold">
                  <span aria-hidden className="h-3.5 w-[3px] rounded-full" style={{ background: hueOfGroup(g.id) }} />{g.title}
                </h3>
                {g.note && <p className="mb-1 text-[12px] text-[var(--muted)]">{g.note}</p>}
                {g.shortcuts.map((s) => <ShortcutRow key={`${s.label}:${s.keys.join()}`} s={s} />)}
              </section>
            ))}
          </div>
        </div>
      )}
    </Dialog>
  );
}

/** Mounted once in the top bar: the global `?` and Cmd/Ctrl+/ keys and the dialog they open. */
export function ShortcutsHost() {
  const [open, setOpen] = useState(false);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.defaultPrevented || e.altKey) return;
      const t = e.target instanceof HTMLElement ? e.target : null;
      const editing = !!t && (t.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName) || !!t.closest(".monaco-editor"));
      const mod = e.metaKey || e.ctrlKey;
      const bare = e.key === "?" && !mod && !editing;
      const chord = mod && !e.shiftKey && e.key === "/" && !t?.closest(".monaco-editor");
      if (!bare && !chord) return;
      e.preventDefault();
      setOpen(true);
    };
    const show = () => setOpen(true);
    window.addEventListener("keydown", onKey);
    window.addEventListener(OPEN_EVENT, show);
    return () => { window.removeEventListener("keydown", onKey); window.removeEventListener(OPEN_EVENT, show); };
  }, []);

  return open ? <ShortcutsDialog onClose={() => setOpen(false)} /> : null;
}
