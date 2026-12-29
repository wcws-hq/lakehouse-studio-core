// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import type { Domain } from "./types";

/** Search text with `key:value` filter tokens, as typed in the Discover search box. */
export type Parsed = {
  text: string;
  type: string;
  domain: string;
  owner: string;
  schema: string;
  tag: string;
  certified: boolean;
  favorite: boolean;
  /** Days back for "modified" filters; 0 = off. */
  modified: number;
};

export const EMPTY: Parsed = { text: "", type: "", domain: "", owner: "", schema: "", tag: "", certified: false, favorite: false, modified: 0 };

const TOKEN = /(type|domain|owner|schema|tag|certified|is|modified):("[^"]*"|\S+)/gi;

const unquote = (v: string) => (v.startsWith('"') && v.endsWith('"') ? v.slice(1, -1) : v);
const quote = (v: string) => (/\s/.test(v) ? `"${v}"` : v);

export function parseQuery(q: string): Parsed {
  const out: Parsed = { ...EMPTY };
  out.text = q.replace(TOKEN, (_m, key: string, raw: string) => {
    const v = unquote(raw);
    switch (key.toLowerCase()) {
      case "type": out.type = v.toLowerCase(); break;
      case "domain": out.domain = v; break;
      case "owner": out.owner = v; break;
      case "schema": out.schema = v; break;
      case "tag": out.tag = v; break;
      case "certified": out.certified = v.toLowerCase() === "true"; break;
      case "is": if (v.toLowerCase() === "favorite") out.favorite = true; break;
      case "modified": out.modified = parseInt(v, 10) || 0; break;
    }
    return "";
  }).replace(/\s+/g, " ").trim();
  return out;
}

export function buildQuery(p: Parsed): string {
  const parts: string[] = [];
  if (p.type) parts.push(`type:${p.type}`);
  if (p.domain) parts.push(`domain:${quote(p.domain)}`);
  if (p.owner) parts.push(`owner:${quote(p.owner)}`);
  if (p.schema) parts.push(`schema:${quote(p.schema)}`);
  if (p.tag) parts.push(`tag:${quote(p.tag)}`);
  if (p.certified) parts.push("certified:true");
  if (p.favorite) parts.push("is:favorite");
  if (p.modified) parts.push(`modified:${p.modified}d`);
  if (p.text) parts.push(p.text);
  return parts.join(" ");
}

export function activeFilterCount(p: Parsed): number {
  return [p.type, p.domain, p.owner, p.schema, p.tag, p.certified, p.favorite, p.modified].filter(Boolean).length;
}

/** Search API parameters for a parsed query. `domains` maps a domain name in the query to its id. */
export function apiParams(p: Parsed, domains: Domain[], sort: string, offset: number, limit = 30): URLSearchParams {
  const a = new URLSearchParams({ sort, limit: String(limit), offset: String(offset) });
  if (p.text) a.set("q", p.text);
  if (p.type) a.set("type", p.type);
  if (p.schema) a.set("schema", p.schema);
  if (p.owner && p.owner !== "me") a.set("owner", p.owner);
  if (p.owner === "me") a.set("mine", "true");
  if (p.domain) a.set("domain", domains.find((d) => d.name.toLowerCase() === p.domain.toLowerCase())?.id ?? "missing");
  if (p.certified) a.set("certified", "true");
  if (p.favorite) a.set("favorite", "true");
  if (p.tag) a.set("tag", p.tag);
  if (p.modified) a.set("modified_days", String(p.modified));
  return a;
}
