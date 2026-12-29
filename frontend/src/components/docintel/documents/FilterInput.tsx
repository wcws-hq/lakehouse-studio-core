// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useRef, useState, type ReactNode, type Ref } from "react";
import { X } from "lucide-react";
import { Input } from "@/components/shell";
import { useDebounced, useLatest } from "../api";

/**
 * A text filter that keeps what the person types and reports it to `onCommit` once they pause. The value is read when the component mounts:
 * give it a new `key` to reset it from outside (a "Clear filters" button).
 */
export function FilterInput({ value, onCommit, label, placeholder, leading, hint, inputRef, className }: {
  value: string;
  onCommit: (value: string) => void;
  label: string;
  placeholder: string;
  leading?: ReactNode;
  /** Shown at the end while the box is empty (a key cap). */
  hint?: ReactNode;
  inputRef?: Ref<HTMLInputElement>;
  className?: string;
}) {
  const [text, setText] = useState(value);
  const settled = useDebounced(text);
  const committed = useRef(value);
  const commit = useLatest(onCommit);
  useEffect(() => {
    if (settled === committed.current) return;
    committed.current = settled;
    commit(settled);
  }, [settled, commit]);
  // The URL changed from outside (Clear filters, browser back): show it, unless it is just the echo of what was typed.
  useEffect(() => {
    if (value === committed.current) return;
    committed.current = value;
    setText(value);
  }, [value]);

  return (
    <Input ref={inputRef} value={text} onChange={(e) => setText(e.target.value)} placeholder={placeholder} aria-label={label} leading={leading} wrapperClassName={className}
      trailing={text ? <button type="button" aria-label={`Clear ${label.toLowerCase()}`} onClick={() => setText("")} className="flex rounded text-[var(--muted)] hover:text-[var(--text)]"><X size={14} /></button> : hint} />
  );
}
