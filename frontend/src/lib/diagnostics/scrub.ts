// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * Client-side scrubbing of every string that leaves the browser as diagnostics. Privacy rules in one place:
 * emails, JWTs, API tokens (lks_, Bearer), long hex and opaque tokens, key=value secrets (password, token, cookie, authorization ...),
 * card-like digit runs, URL userinfo, URL fragments and URL query strings (only allow-listed keys keep a value) never survive.
 * Pure TypeScript with no imports so plain Node can run it (scripts/test-diagnostics.mjs). `scrub` is idempotent and linear in the
 * input: the input is cut to a bounded size before any pattern runs, and the output is cut to the cap.
 */

/** Query keys whose value is kept in a URL (the workspace setting `privacy.query_keys_allowed` is a subset of these plus its own list). */
const DEFAULT_QUERY_KEYS: readonly string[] = ["tab", "page", "sort", "view"];

export const MAX_MESSAGE = 1000;
const MAX_STACK = 4000;
export const MAX_CRUMB = 200;

const ELLIPSIS = "\u2026";
const MASK = "[x]";
/** How much raw input is looked at per kept output character: scrubbing shrinks text, so a little slack keeps the cut from hiding content. */
const INPUT_SLACK = 4;

const LONE_SURROGATE = /[\uD800-\uDBFF](?![\uDC00-\uDFFF])|(?<![\uD800-\uDBFF])[\uDC00-\uDFFF]/g;
const CONTROL = /[\u0000-\u0008\u000B\u000C\u000E-\u001F\u007F]/g;
const ABSOLUTE_URL = /\b(?:https?|wss?):\/\/[^\s"'<>`\\^{}|]+/gi;
const RELATIVE_URL = /(?<![\w.:/])\/[^\s"'<>`?#]*(?:\?[^\s"'<>`#]*)?(?:#[^\s"'<>`]*)?/g;
const HEADER_LINE = /((?:proxy-)?authorization|set-cookie|cookie)(["']?\s*[:=]\s*)[^\n]+/gi;
const SECRET_PAIR = /(password|passwd|pwd|secret|token|api[_-]?key|apikey|authorization|cookie|credential)([\w.-]{0,24}["']?\s*[:=]\s*)(\[x\]|"[^"\n]*"|'[^'\n]*'|[^\s,;&"'}\])]+)/gi;
const JWT = /eyJ[\w-]{8,}(?:\.[\w-]+){0,2}/g;
const BEARER = /\bbearer\s+[\w.~+/=-]+/gi;
const BASIC = /\bbasic\s+[A-Za-z0-9+/]{12,}={0,2}/gi;
const LKS_TOKEN = /lks_[\w-]{6,}/g;
const EMAIL = /[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9-]{1,63}(?:\.[A-Za-z0-9-]{1,63})+/g;
const CARD = /(?<![\w-])(?:\d[ -]?){12,18}\d(?![\w-])/g;
const LONG_HEX = /(?<![0-9A-Fa-f])[0-9A-Fa-f]{24,}/g;
const OPAQUE = /[A-Za-z0-9_-]{32,}/g;
const OPAQUE_B64 = /[A-Za-z0-9+/]{32,}={0,2}/g;

/** Drops a trailing half of a surrogate pair left by a cut. */
function whole(text: string): string {
  const last = text.charCodeAt(text.length - 1);
  return last >= 0xd800 && last <= 0xdbff ? text.slice(0, -1) : text;
}

function cap(text: string, max: number): string {
  if (text.length <= max) return text;
  return whole(text.slice(0, Math.max(0, max - 1))) + ELLIPSIS;
}

/** Keeps `key=value` only for allow-listed keys with a plain value; every other key stays visible but its value is masked, pairs without a key are dropped. */
function cleanQuery(query: string, keys: ReadonlySet<string>): string {
  const kept: string[] = [];
  for (const pair of query.split("&").slice(0, 12)) {
    const at = pair.indexOf("=");
    if (at < 1) continue;
    const key = pair.slice(0, at);
    if (!/^[\w.[\]-]{1,40}$/.test(key)) continue;
    const value = pair.slice(at + 1);
    kept.push(keys.has(key.toLowerCase()) && /^[\w.-]{0,40}$/.test(value) ? `${key}=${value}` : `${key}=${MASK}`);
  }
  return kept.length > 0 ? `?${kept.join("&")}` : "";
}

/** One URL with its userinfo, fragment and non-allow-listed query values removed. */
function cleanUrl(url: string, keys: ReadonlySet<string>): string {
  let out = url;
  const hash = out.indexOf("#");
  if (hash >= 0) out = out.slice(0, hash);
  out = out.replace(/^([a-z][a-z0-9+.-]*:\/\/)[^/?#]*@/i, "$1");
  const q = out.indexOf("?");
  return q >= 0 ? out.slice(0, q) + cleanQuery(out.slice(q + 1), keys) : out;
}

/** Scrubs URLs found in text: absolute ones fully, relative paths only where they carry a query or a fragment. */
function scrubUrls(text: string, keys: ReadonlySet<string>): string {
  const absolute = text.replace(ABSOLUTE_URL, (m) => {
    const trailing = /[.,;:!?'"]+$/.exec(m)?.[0] ?? "";
    return cleanUrl(trailing ? m.slice(0, -trailing.length) : m, keys) + trailing;
  });
  return absolute.replace(RELATIVE_URL, (m) => (m.includes("?") || m.includes("#") ? cleanUrl(m, keys) : m));
}

/** A long run counts as a token when it is mixed like random output: letters with digits, or both cases in meaningful amounts (so camelCase names and kebab-case words survive). */
function looksRandom(run: string, needsCases: boolean): boolean {
  const letters = run.replace(/[^A-Za-z]/g, "");
  if (letters.length === 0) return false;
  const upper = letters.replace(/[^A-Z]/g, "").length;
  const lower = letters.length - upper;
  const mixedCase = upper >= letters.length * 0.3 && lower >= letters.length * 0.3;
  if (needsCases) return /\d/.test(run) && mixedCase;
  return /\d/.test(run) || mixedCase;
}

function redact(text: string, keys: ReadonlySet<string>): string {
  let out = text.replace(LONE_SURROGATE, "\uFFFD").replace(CONTROL, "");
  out = scrubUrls(out, keys);
  out = out.replace(HEADER_LINE, `$1$2${MASK}`);
  out = out.replace(SECRET_PAIR, `$1$2${MASK}`);
  out = out.replace(JWT, "[jwt]").replace(BEARER, "Bearer [token]").replace(BASIC, "Basic [token]").replace(LKS_TOKEN, "[token]");
  out = out.replace(EMAIL, "[email]").replace(CARD, "[card]").replace(LONG_HEX, "[hex]");
  out = out.replace(OPAQUE, (m) => (looksRandom(m, false) ? "[token]" : m));
  return out.replace(OPAQUE_B64, (m) => (looksRandom(m, true) ? "[token]" : m));
}

/**
 * The safe form of any text. `max` is the output cap (an ellipsis marks a cut); `queryKeys` the URL query keys that keep their value.
 * Idempotent: `scrub(scrub(x)) === scrub(x)`. Cutting can split a placeholder, so the passes repeat until the text no longer changes.
 */
export function scrub(text: unknown, max: number = MAX_MESSAGE, queryKeys: readonly string[] = DEFAULT_QUERY_KEYS): string {
  if (typeof text !== "string" || max <= 0) return "";
  const keys = new Set(queryKeys.map((k) => k.toLowerCase()));
  let input = text;
  const limit = max * INPUT_SLACK;
  if (input.length > limit) input = input.slice(0, limit).replace(/\S+$/, ""); // never keep half of a trailing word: it could be the front of a token
  let current = cap(redact(input, keys), max);
  for (let i = 0; i < 6; i++) {
    const next = cap(redact(current, keys), max);
    if (next === current) return current;
    current = next;
  }
  return current;
}

const EXTENSION_FRAME = /(?:chrome|moz|safari|safari-web|ms-browser)-extension:\/\/|extensions::/i;
const V8_FRAME = /^(?:(.+?) \((.+):(\d+):(\d+)\)|(.+):(\d+):(\d+))$/;
const GECKO_FRAME = /^(.*?)@(.+?):(\d+)(?::(\d+))?$/;
const MAX_FRAMES = 40;
const MAX_LINE = 400;

/** The path of a script URL: no origin, no query, no fragment. Opaque schemes (blob:, data:) have no path worth keeping. */
function framePath(url: string): string {
  if (/^(?:blob|data):/i.test(url)) return "<anonymous>";
  return url.replace(/^[a-z][a-z0-9+.-]*:\/\/[^/]*/i, "").replace(/[?#].*$/, "").slice(0, 160) || "<anonymous>";
}

function frame(fn: string | undefined, url: string, line: string, col: string | undefined): string {
  const name = fn ? scrub(fn, 80) : "";
  const where = `${framePath(url)}:${line}${col ? `:${col}` : ""}`;
  return name ? `at ${name} (${where})` : `at ${where}`;
}

/**
 * A stack trace without anything a source map or a URL could leak: frame URLs lose their origin, query and fragment (file path, function, line and
 * column stay), browser extension frames are dropped, other lines are scrubbed, and the whole is cut to `max` characters on a line boundary.
 */
export function trimStack(stack: unknown, max: number = MAX_STACK): string | null {
  if (typeof stack !== "string" || stack.trim() === "") return null;
  const lines: string[] = [];
  for (const raw of stack.slice(0, max * INPUT_SLACK).split("\n")) {
    if (lines.length >= MAX_FRAMES) break;
    const text = raw.trim().slice(0, MAX_LINE);
    if (!text || EXTENSION_FRAME.test(text)) continue;
    const body = text.startsWith("at ") ? text.slice(3) : null;
    const v8 = body === null ? null : V8_FRAME.exec(body);
    if (v8) {
      lines.push(v8[2] === undefined ? frame(undefined, v8[5], v8[6], v8[7]) : frame(v8[1], v8[2], v8[3], v8[4]));
      continue;
    }
    const gecko = body === null ? GECKO_FRAME.exec(text) : null;
    if (gecko) {
      lines.push(frame(gecko[1] || undefined, gecko[2], gecko[3], gecko[4]));
      continue;
    }
    lines.push(scrub(text, 300));
  }
  let out = "";
  for (const line of lines) {
    if (out.length + line.length + 1 > max) break;
    out += out ? `\n${line}` : line;
  }
  return out === "" ? null : out;
}
