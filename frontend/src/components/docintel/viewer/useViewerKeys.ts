// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, type RefObject } from "react";
import { useLatest } from "../api";
import type { LayerId } from "./model";

type ViewerKeyActions = {
  page: (delta: 1 | -1) => void;
  zoom: (action: "in" | "out" | "reset") => void;
  layer: (id: LayerId) => void;
  field: (delta: 1 | -1) => void;
  edit: () => void;
  clear: () => void;
};

/** True while the keys belong to something else: a text field, the code editor, a dialog or an open menu. */
function busy(target: EventTarget | null): boolean {
  const el = target as HTMLElement | null;
  if (!el || !el.tagName) return false;
  if (el.isContentEditable || el.tagName === "INPUT" || el.tagName === "TEXTAREA" || el.tagName === "SELECT") return true;
  return el.closest(".monaco-editor, [role=dialog], [role=listbox], [role=menu], [data-ls-popover]") !== null;
}

/**
 * Keyboard of the viewer. On the document page the keys work anywhere on the page; embedded in the review screen (`inline`) they work while focus
 * is inside the viewer and leave the keys the review screen owns (page and field keys, edit) alone. Nothing happens while typing.
 */
export function useViewerKeys(scope: RefObject<HTMLElement | null>, mode: "page" | "inline", actions: ViewerKeyActions): void {
  const run = useLatest((e: KeyboardEvent) => {
    if (e.defaultPrevented || e.ctrlKey || e.metaKey || e.altKey || busy(e.target)) return;
    const inline = mode === "inline";
    const key = e.key.length === 1 ? e.key.toLowerCase() : e.key;
    switch (key) {
      case "[":
        if (!inline) { e.preventDefault(); actions.page(-1); }
        return;
      case "]":
        if (!inline) { e.preventDefault(); actions.page(1); }
        return;
      case "k":
        if (!inline) { e.preventDefault(); actions.page(-1); }
        return;
      case "j":
        if (!inline) { e.preventDefault(); actions.page(1); }
        return;
      case "PageUp":
        e.preventDefault();
        actions.page(-1);
        return;
      case "PageDown":
        e.preventDefault();
        actions.page(1);
        return;
      case "+":
        actions.zoom("in");
        return;
      case "=":
        actions.zoom("in");
        return;
      case "-":
        actions.zoom("out");
        return;
      case "0":
        actions.zoom("reset");
        return;
      case "f":
        actions.layer("fields");
        return;
      case "b":
        actions.layer("blocks");
        return;
      case "t":
        actions.layer("tables");
        return;
      case "g":
        actions.layer("figures");
        return;
      case "n":
        if (!inline) actions.field(1);
        return;
      case "p":
        if (!inline) actions.field(-1);
        return;
      case "e":
        if (!inline) { e.preventDefault(); actions.edit(); }
        return;
      case "Escape":
        if (!document.querySelector("[data-ls-popover]")) actions.clear();
        return;
    }
  });
  useEffect(() => {
    const target: HTMLElement | Document | null = mode === "page" ? document : scope.current;
    if (!target) return;
    const onKey = (e: Event) => run(e as KeyboardEvent);
    target.addEventListener("keydown", onKey);
    return () => target.removeEventListener("keydown", onKey);
  }, [mode, scope, run]);
}
