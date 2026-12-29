// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useRouter } from "next/navigation";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { Btn, Modal } from "@/components/admin/ui";
import type { PolicyBody } from "../types";

/** A copy of `body` with the value at the dotted `path` replaced (every object on the way is copied, nothing is mutated). */
export function setPath(body: PolicyBody, path: string, value: unknown): PolicyBody {
  const keys = path.split(".");
  const walk = (node: unknown, i: number): unknown => {
    const key = keys[i];
    const current = node as Record<string, unknown>;
    return { ...current, [key]: i === keys.length - 1 ? value : walk(current[key], i + 1) };
  };
  return walk(body, 0) as PolicyBody;
}

export function sameValue(a: unknown, b: unknown): boolean {
  if (a === b) return true;
  if (typeof a !== "object" || typeof b !== "object" || a === null || b === null) return false;
  if (Array.isArray(a) !== Array.isArray(b)) return false;
  const ka = Object.keys(a);
  const kb = Object.keys(b);
  if (ka.length !== kb.length) return false;
  return ka.every((k) => k in b && sameValue((a as Record<string, unknown>)[k], (b as Record<string, unknown>)[k]));
}

/**
 * Guards leaving a page with unsaved edits: closing or reloading the tab asks the browser to confirm, a click on any in-app link and the Back button
 * open a "Leave without saving" dialog. Returns the dialog; render it once.
 */
export function useUnsavedGuard(dirty: boolean): ReactNode {
  const router = useRouter();
  const [pending, setPending] = useState<string | null>(null);
  const armed = useRef(dirty);
  const sentinel = useRef(false);

  useEffect(() => { armed.current = dirty; }, [dirty]);

  useEffect(() => {
    if (!dirty) return;
    const warn = (e: BeforeUnloadEvent) => { e.preventDefault(); };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [dirty]);

  useEffect(() => {
    if (!dirty) return;
    const onClick = (e: MouseEvent) => {
      if (!armed.current || e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
      const a = (e.target as Element | null)?.closest?.("a[href]") as HTMLAnchorElement | null;
      if (!a || (a.target && a.target !== "_self") || a.hasAttribute("download")) return;
      const url = new URL(a.href, window.location.href);
      if (url.origin !== window.location.origin || (url.pathname === window.location.pathname && url.search === window.location.search)) return;
      e.preventDefault();
      e.stopPropagation();
      setPending(url.pathname + url.search + url.hash);
    };
    document.addEventListener("click", onClick, true);
    return () => document.removeEventListener("click", onClick, true);
  }, [dirty]);

  useEffect(() => {
    if (!dirty) return;
    if (!sentinel.current) { window.history.pushState({ aiGovernanceGuard: true }, "", window.location.href); sentinel.current = true; }
    const onPop = () => {
      if (!armed.current) return;
      window.history.pushState({ aiGovernanceGuard: true }, "", window.location.href);
      setPending("back");
    };
    window.addEventListener("popstate", onPop);
    return () => window.removeEventListener("popstate", onPop);
  }, [dirty]);

  if (pending === null) return null;
  const leave = () => {
    armed.current = false;
    const target = pending;
    setPending(null);
    if (target === "back") window.history.go(-2); // past the guard entry and the page itself
    else router.push(target);
  };
  return (
    <Modal title="Leave without saving?" onClose={() => setPending(null)} width={440}
      footer={<><Btn onClick={() => setPending(null)}>Keep editing</Btn><Btn variant="danger" onClick={leave}>Leave without saving</Btn></>}>
      <p>You changed this template and did not save a new version. If you leave now, those changes are lost.</p>
    </Modal>
  );
}
