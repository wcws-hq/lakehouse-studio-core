// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * Coarse facts about the browser that go with an event: browser family and major version, OS family, theme, viewport size, online flag.
 * Nothing that identifies a device (no full user agent string, no language, no plugins, no fingerprint), and ids are random per event or per tab.
 */

export type Env = { browser: string; os: string; theme: string; viewport: string; online: boolean };

const BROWSERS: [RegExp, string][] = [
  [/Edg(?:e|A|iOS)?\/(\d+)/, "Edge"],
  [/OPR\/(\d+)/, "Opera"],
  [/Firefox\/(\d+)|FxiOS\/(\d+)/, "Firefox"],
  [/Chrome\/(\d+)|CriOS\/(\d+)/, "Chrome"],
  [/Version\/(\d+)[\s\S]*Safari/, "Safari"],
];

const OSES: [RegExp, string][] = [
  [/Windows/, "Windows"],
  [/Android/, "Android"],
  [/iPhone|iPad|iPod/, "iOS"],
  [/Mac OS X|Macintosh/, "macOS"],
  [/CrOS/, "ChromeOS"],
  [/Linux|X11/, "Linux"],
];

function parseBrowser(ua: string): string {
  for (const [pattern, name] of BROWSERS) {
    const m = pattern.exec(ua);
    if (m) return `${name} ${m[1] ?? m[2] ?? ""}`.trim();
  }
  return "unknown";
}

function parseOs(ua: string): string {
  return OSES.find(([pattern]) => pattern.test(ua))?.[1] ?? "unknown";
}

let cachedUa: { ua: string; browser: string; os: string } | null = null;

/** The environment right now. Safe to call anywhere: outside a browser it returns neutral values. */
export function readEnv(): Env {
  if (typeof window === "undefined") return { browser: "unknown", os: "unknown", theme: "unknown", viewport: "0x0", online: true };
  const ua = navigator.userAgent;
  if (cachedUa?.ua !== ua) cachedUa = { ua, browser: parseBrowser(ua), os: parseOs(ua) };
  return {
    browser: cachedUa.browser,
    os: cachedUa.os,
    theme: document.documentElement.dataset.theme || "oled",
    viewport: `${window.innerWidth}x${window.innerHeight}`,
    online: navigator.onLine,
  };
}

const ALPHABET = "abcdefghijklmnopqrstuvwxyz0123456789";

/** A random id of 8 to 40 characters from [a-z0-9]: used for event ids, report ids and the tab's session id. */
export function randomId(length = 24): string {
  const bytes = new Uint8Array(length);
  if (typeof crypto !== "undefined" && typeof crypto.getRandomValues === "function") crypto.getRandomValues(bytes);
  else for (let i = 0; i < length; i++) bytes[i] = Math.floor(Math.random() * 256);
  return Array.from(bytes, (b) => ALPHABET[b % ALPHABET.length]).join("");
}

const SESSION_KEY = "ls-diag-session";
let sessionId: string | null = null;

/** One random id per browser tab (it survives a reload, not a new tab) so the server can group what happened in one visit. */
export function tabSessionId(): string {
  if (sessionId) return sessionId;
  try {
    const stored = sessionStorage.getItem(SESSION_KEY);
    if (stored && /^[A-Za-z0-9_-]{8,40}$/.test(stored)) return (sessionId = stored);
    sessionId = randomId(24);
    sessionStorage.setItem(SESSION_KEY, sessionId);
  } catch {
    sessionId ??= randomId(24); // storage unavailable: the id lives as long as the page
  }
  return sessionId;
}
