// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { MAX_CRUMB, scrub } from "./scrub";
import type { Breadcrumb, BreadcrumbData, BreadcrumbType } from "./types";

/**
 * The last 50 steps of a visit: page changes (route templates only), clicks and shortcuts, API calls (method, template, status, duration, trace id),
 * toasts, dialogs, setting toggles. Privacy rules: a click is recorded by the control's ACCESSIBLE NAME and ROLE only (aria-label, label text,
 * button or link text up to 60 characters); the value of an input, textarea, select or editable area is never read, password fields and anything
 * under [data-diag-ignore] are skipped; no placeholder, no typed text, no clipboard. The buffer lives in memory and is only sent with an error report.
 */

const MAX_CRUMBS = 50;
const MAX_NAME = 60;
const MAX_DOM_NODES = 40;

let ring: Breadcrumb[] = [];
let recording = false;

/** Turns recording on or off; switching it off forgets what was recorded. */
export function setBreadcrumbsRecording(on: boolean): void {
  recording = on;
  if (!on) ring = [];
}

function cleanData(data: BreadcrumbData): BreadcrumbData {
  const out: BreadcrumbData = {};
  if (typeof data.method === "string") out.method = data.method.toUpperCase().slice(0, 10);
  if (typeof data.route === "string") out.route = data.route.slice(0, 160);
  if (Number.isFinite(data.status)) out.status = data.status;
  if (Number.isFinite(data.duration_ms)) out.duration_ms = Math.max(0, Math.round(data.duration_ms as number));
  if (typeof data.trace_id === "string" && /^[0-9a-f]{32}$/i.test(data.trace_id)) out.trace_id = data.trace_id;
  return out;
}

export function addBreadcrumb(type: BreadcrumbType, message: string, data?: BreadcrumbData): void {
  if (!recording) return;
  const crumb: Breadcrumb = { ts: Date.now(), type, message: scrub(message, MAX_CRUMB) };
  if (data) crumb.data = cleanData(data);
  ring.push(crumb);
  if (ring.length > MAX_CRUMBS) ring.splice(0, ring.length - MAX_CRUMBS);
}

/** A copy of the buffer, oldest first. */
export function recentBreadcrumbs(): Breadcrumb[] {
  return ring.map((c) => (c.data ? { ...c, data: { ...c.data } } : { ...c }));
}

// ---------------------------------------------------------------------------------------------------------------- accessible names

const CONTROL = 'button,a[href],summary,input,select,textarea,[contenteditable],[role="button"],[role="link"],[role="menuitem"],[role="menuitemcheckbox"],[role="menuitemradio"],[role="tab"],[role="switch"],[role="checkbox"],[role="radio"],[role="option"],[role="combobox"],[role="textbox"],[role="searchbox"],[role="slider"]';
const FIELD = "input,textarea,select,[contenteditable],[role='textbox'],[role='combobox'],[role='searchbox'],[role='listbox'],[role='spinbutton'],[role='slider']";
const BUTTON_INPUT = new Set(["button", "submit", "reset", "image"]);
const FIELD_ROLES = new Set(["textbox", "combobox", "searchbox", "listbox", "spinbutton", "slider"]);

function inputRole(input: HTMLInputElement): string {
  if (BUTTON_INPUT.has(input.type)) return "button";
  if (input.type === "checkbox" || input.type === "radio") return input.type;
  if (input.type === "range") return "slider";
  return input.type === "search" ? "searchbox" : "textbox";
}

function roleOf(el: Element): string {
  const explicit = el.getAttribute("role")?.split(" ")[0];
  if (explicit) return explicit;
  const tag = el.tagName.toLowerCase();
  if (tag === "a") return "link";
  if (tag === "select") return "combobox";
  if (tag === "textarea" || el.hasAttribute("contenteditable")) return "textbox";
  if (tag === "input") return inputRole(el as HTMLInputElement);
  return "button"; // button and summary
}

/** Visible text of a node without the content of any form control inside it. */
function plainText(node: Element | null): string {
  if (!node || node.querySelectorAll("*").length > MAX_DOM_NODES) return "";
  const copy = node.cloneNode(true) as Element;
  copy.querySelectorAll(`${FIELD},script,style`).forEach((n) => n.remove());
  return copy.textContent ?? "";
}

function squash(text: string): string {
  return scrub(text.replace(/\s+/g, " ").trim(), MAX_NAME);
}

function referencedText(el: Element): string {
  const ids = el.getAttribute("aria-labelledby")?.split(/\s+/).filter(Boolean).slice(0, 4) ?? [];
  return ids.map((id) => { const ref = document.getElementById(id); return ref && !ref.matches(FIELD) ? plainText(ref) : ""; }).join(" ");
}

/**
 * The role and accessible name of the control a click or key landed on, or null when it has none, is a password field, or is marked
 * `data-diag-ignore`. For a form control only its label counts, never its value or placeholder.
 */
function describeControl(from: EventTarget | null): { role: string; name: string } | null {
  if (!(from instanceof Element)) return null;
  const el = from.closest(CONTROL);
  if (!el || el.closest("[data-diag-ignore]")) return null;
  if (el instanceof HTMLInputElement && (el.type === "password" || el.type === "hidden")) return null;
  const role = roleOf(el);
  const isField = FIELD_ROLES.has(role) || el.matches(FIELD);
  const labelled = el.getAttribute("aria-label")?.trim() || referencedText(el) || (el instanceof HTMLInputElement || el instanceof HTMLSelectElement || el instanceof HTMLTextAreaElement ? plainText(el.labels?.[0] ?? null) : "");
  const name = squash(labelled || (isField ? "" : plainText(el) || el.getAttribute("title") || el.querySelector("img[alt]")?.getAttribute("alt") || ""));
  return name ? { role, name } : null;
}

// ---------------------------------------------------------------------------------------------------------------- DOM listeners

const MODIFIER_KEYS = new Set(["Control", "Shift", "Alt", "Meta", "CapsLock", "Dead"]);
const CLIPBOARD_KEYS = new Set(["c", "v", "x", "a", "z", "y"]);

function shortcutOf(e: KeyboardEvent): string | null {
  if (e.repeat || MODIFIER_KEYS.has(e.key)) return null;
  const mod = e.ctrlKey || e.metaKey || e.altKey;
  if (!mod && e.key !== "Escape") return null;
  if (mod && CLIPBOARD_KEYS.has(e.key.toLowerCase())) return null;
  const key = e.key.length === 1 ? e.key.toUpperCase() : e.key;
  return [e.ctrlKey && "Ctrl", e.metaKey && "Meta", e.altKey && "Alt", e.shiftKey && "Shift", key].filter(Boolean).join("+");
}

/**
 * Records clicks and shortcuts on labeled controls as breadcrumbs. `onAction` receives "role: name" for every labeled click (the optional full UX trail).
 * Returns the function that removes the listeners.
 */
export function installDomBreadcrumbs(onAction: (label: string) => void): () => void {
  const onClick = (e: MouseEvent) => {
    try {
      const control = describeControl(e.target);
      if (!control) return;
      const label = `${control.role}: ${control.name}`;
      addBreadcrumb("click", label);
      onAction(label);
    } catch { /* a breadcrumb must never disturb the page */ }
  };
  const onKey = (e: KeyboardEvent) => {
    try {
      const combo = shortcutOf(e);
      if (!combo || (e.target instanceof Element && e.target.closest("[data-diag-ignore]"))) return;
      const control = describeControl(e.target);
      addBreadcrumb("key", control ? `${combo} on ${control.role}: ${control.name}` : combo);
    } catch { /* same */ }
  };
  document.addEventListener("click", onClick, { capture: true, passive: true });
  document.addEventListener("keydown", onKey, { capture: true, passive: true });
  return () => {
    document.removeEventListener("click", onClick, { capture: true });
    document.removeEventListener("keydown", onKey, { capture: true });
  };
}
