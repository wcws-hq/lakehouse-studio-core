// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useRef, useState } from "react";
import { Bot, User, Users, X } from "lucide-react";
import { Input, Popover, Spinner } from "@/components/shell";
import { DIRECTORY_MIN_CHARS, DIRECTORY_RESULTS, directoryKey, useDirectorySearch, type DirectoryEntry, type DirectoryKind } from "./directory";

const ICONS = { user: User, group: Users, service_principal: Bot } as const;
const SUBJECTS: Record<DirectoryKind, string> = { user: "people", group: "groups", service_principal: "service principals" };

/** "people and groups", "people", ... for hints and empty states. */
export function directorySubject(kinds: DirectoryKind[]): string {
  const words = kinds.map((k) => SUBJECTS[k]);
  return words.length > 1 ? `${words.slice(0, -1).join(", ")} and ${words[words.length - 1]}` : words[0] ?? "people";
}

/** A name with the icon of its kind in front of it. */
export function DirectoryName({ entry, className }: { entry: Pick<DirectoryEntry, "kind" | "name">; className?: string }) {
  const Icon = ICONS[entry.kind];
  return <span className={`flex w-fit max-w-full items-center gap-1.5 whitespace-nowrap ${className ?? ""}`}><Icon size={14} className="shrink-0 text-[var(--muted)]" aria-hidden /><span className="truncate">{entry.name}</span></span>;
}

export type DirectoryPickerProps = {
  /** What may be found; people and groups unless told otherwise. */
  kinds?: DirectoryKind[];
  onPick: (entry: DirectoryEntry) => void;
  /** Entries already chosen (`directoryKey`); they are not offered again. */
  exclude?: Set<string>;
  /** The accessible name of the search box. */
  label: string;
  placeholder?: string;
  autoFocus?: boolean;
  disabled?: boolean;
  wrapperClassName?: string;
  /** Fixed rows offered while the typed text matches their name (for example "account users"); they are never looked up on the server. */
  extra?: DirectoryEntry[];
};

/**
 * Type-ahead over the directory: waits for a pause, needs 2 or more characters, lists at most 10 matches and never the whole directory. Shows what it is doing
 * (hint, searching, no match, failure) in the list under the box.
 */
export function DirectoryPicker({ kinds = ["user", "group"], onPick, exclude, label, placeholder, autoFocus, disabled, wrapperClassName, extra }: DirectoryPickerProps) {
  const [text, setText] = useState("");
  const [open, setOpen] = useState(false);
  const anchor = useRef<HTMLSpanElement>(null);
  const search = useDirectorySearch(text, kinds);
  const term = search.query.toLowerCase();
  const extras = term.length >= DIRECTORY_MIN_CHARS ? (extra ?? []).filter((e) => e.name.toLowerCase().includes(term)) : [];
  const items = [...extras, ...search.items].filter((e) => !exclude?.has(directoryKey(e)));
  const subject = directorySubject(kinds);

  const pick = (entry: DirectoryEntry) => {
    onPick(entry);
    setText("");
    setOpen(false);
  };

  return (
    <>
      <span ref={anchor} className="block min-w-0 flex-1">
        <Input value={text} wrapperClassName={wrapperClassName ?? "w-full"} aria-label={label} placeholder={placeholder ?? `Type to find ${subject}`} autoFocus={autoFocus} disabled={disabled}
          maxLength={100} autoComplete="off" aria-expanded={open} aria-haspopup="listbox"
          onChange={(e) => { setText(e.target.value); setOpen(true); }} onFocus={() => setOpen(true)}
          trailing={text ? <button type="button" aria-label="Clear" onClick={() => setText("")} className="flex rounded text-[var(--muted)] hover:text-[var(--text)]"><X size={14} /></button> : null}
          onKeyDown={(e) => {
            if (e.key === "Escape" && open) { e.stopPropagation(); setOpen(false); }
            else if (e.key === "Enter") { e.preventDefault(); if (items[0]) pick(items[0]); }
          }} />
      </span>
      <Popover anchorRef={anchor} open={open} onClose={() => setOpen(false)} matchWidth className="max-h-60 overflow-auto p-1" role="listbox" label={`Matching ${subject}`}>
        {search.tooShort && extras.length === 0 && <div className="px-3 py-2 text-[var(--muted)]">Type at least {DIRECTORY_MIN_CHARS} characters to find {subject}.</div>}
        {!search.tooShort && search.loading && items.length === 0 && <div className="flex items-center gap-2 px-3 py-2 text-[var(--muted)]"><Spinner size={14} label="Searching" />Searching...</div>}
        {!search.tooShort && search.error && <div role="alert" className="px-3 py-2 text-[var(--err)]">{search.error}</div>}
        {!search.tooShort && !search.loading && !search.error && items.length === 0 && <div className="px-3 py-2 text-[var(--muted)]">No matching {subject}.</div>}
        {items.map((o) => (
          <button key={directoryKey(o)} type="button" role="option" aria-selected={false} onClick={() => pick(o)}
            className="flex w-full cursor-pointer items-center justify-between gap-3 rounded-md px-2.5 py-1.5 text-left hover:bg-[var(--hover)] focus:bg-[var(--hover)]">
            <DirectoryName entry={o} />
            <span className="truncate text-[var(--muted)]">{o.kind === "group" ? "Group" : o.username !== o.name ? o.username : ""}</span>
          </button>
        ))}
        {!search.tooShort && search.items.length >= DIRECTORY_RESULTS && <div className="px-3 py-1.5 text-[12px] text-[var(--muted)]">Showing the first {DIRECTORY_RESULTS}. Type more to narrow the list.</div>}
      </Popover>
    </>
  );
}
