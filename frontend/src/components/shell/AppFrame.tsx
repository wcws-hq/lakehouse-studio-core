// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Suspense, useEffect, useRef, type ReactNode } from "react";
import { usePathname } from "next/navigation";
import { isEditorRoute } from "@/components/nav";
import { closeNavDrawer, useNavLayout } from "./navState";
import { cx } from "./cx";
import { ErrorBoundary } from "./ErrorBoundary";
import { RouteTitle } from "./RouteTitle";

/**
 * The sidebar as an overlay drawer for narrow windows: a backdrop that closes it, Escape, focus moved in and returned on close,
 * Tab kept inside, and a click on any link in it closes it (a route change closes it too, see AppFrame).
 */
function NavDrawer({ children }: { children: ReactNode }) {
  const panel = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const el = panel.current;
    if (!el) return;
    const prev = document.activeElement as HTMLElement | null;
    el.focus();
    const key = (e: KeyboardEvent) => {
      const inside = el.contains(document.activeElement);
      const stacked = [...document.querySelectorAll("[role=dialog][aria-modal=true]")].some((d) => d !== el) || document.querySelector("[data-ls-popover]"); // a dialog or open menu above takes the key first
      if (e.key === "Escape" && !stacked) { e.stopPropagation(); closeNavDrawer(); }
      if (e.key === "Tab" && inside) {
        const f = [...el.querySelectorAll<HTMLElement>("a[href], button:not([disabled]), input:not([disabled]), [tabindex]:not([tabindex='-1'])")];
        if (!f.length) return;
        const i = f.indexOf(document.activeElement as HTMLElement);
        if (e.shiftKey && i <= 0) { e.preventDefault(); f[f.length - 1].focus(); }
        else if (!e.shiftKey && i === f.length - 1) { e.preventDefault(); f[0].focus(); }
      }
    };
    document.addEventListener("keydown", key);
    return () => { document.removeEventListener("keydown", key); prev?.focus?.(); };
  }, []);
  return (
    <div className="absolute inset-0 z-40">
      <div className="ls-fade absolute inset-0 bg-[var(--overlay)]" aria-hidden onClick={closeNavDrawer} />
      <div ref={panel} role="dialog" aria-modal="true" aria-label="Navigation" tabIndex={-1}
        onClick={(e) => { if ((e.target as HTMLElement).closest("a[href]")) closeNavDrawer(); }}
        className="ls-fade absolute inset-y-0 left-0 max-w-[85vw] border-r border-[var(--line)] bg-[var(--shell)] shadow-[var(--shadow-menu)] outline-none">
        {children}
      </div>
    </div>
  );
}

/**
 * Everything below the top bar: the sidebar (hidden when collapsed) and the rounded content panel.
 * Editor routes (notebooks, query files) collapse the sidebar and let the panel fill the whole area edge to edge.
 * Below the `md` breakpoint the sidebar is an overlay drawer over a full-width content panel.
 */
export function AppFrame({ sidebar, children }: { sidebar: ReactNode; children: ReactNode }) {
  const path = usePathname();
  const editor = isEditorRoute(path);
  const { collapsed, narrow } = useNavLayout(editor);
  const drawer = narrow && !collapsed;

  // The drawer is per page: it closes on navigation and when the window grows past the breakpoint, and never outlives the shell.
  useEffect(() => { closeNavDrawer(); }, [path, narrow]);
  useEffect(() => closeNavDrawer, []);

  const nav = <ErrorBoundary name="sidebar" variant="compact" className="w-60 shrink-0 border-r border-[var(--line)]">{sidebar}</ErrorBoundary>;

  return (
    <div className="relative flex min-h-0 flex-1 bg-[var(--shell)]">
      <RouteTitle />
      {!narrow && !collapsed && nav}
      {drawer && <NavDrawer>{nav}</NavDrawer>}
      <main id="main" tabIndex={-1} inert={drawer || undefined} className={cx("min-w-0 flex-1 overflow-auto bg-[var(--bg)] outline-none",
        editor ? "rounded-none" : cx("mb-1 mr-1 rounded-xl border border-[var(--line)] bg-no-repeat shadow-[var(--shadow-card)] [background-image:var(--panel-glow)] max-md:m-0 max-md:rounded-none max-md:border-x-0 max-md:border-b-0 max-md:shadow-none", collapsed && "ml-1"))}>
        <ErrorBoundary name="main" resetKey={path} className="h-full">
          <Suspense fallback={null}>{children}</Suspense>
        </ErrorBoundary>
      </main>
    </div>
  );
}
