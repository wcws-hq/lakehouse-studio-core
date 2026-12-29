// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { API } from "@/app/lib";
import { GOV_API, type FieldError, type PolicyBody } from "./types";

export type SummaryOut = { summary: string[]; body: PolicyBody };

/** The result of checking a draft on the server: the plain sentences, or the field errors by dotted path (`dlp.custom.0.pattern`). */
export type DraftCheck = { summary: string[]; errors: null } | { summary: null; errors: FieldError[] };

type Violation = { loc?: (string | number)[]; path?: string; msg?: string };

function fieldErrors(detail: unknown): FieldError[] | null {
  if (!Array.isArray(detail) || detail.length === 0) return null;
  const out: FieldError[] = [];
  for (const d of detail as Violation[]) {
    if (!d || typeof d.msg !== "string") return null;
    const loc = (d.loc ?? []).filter((p) => p !== "body");
    out.push({ loc, path: d.path ?? loc.join("."), msg: d.msg, type: "value_error" });
  }
  return out;
}

/**
 * Ask the server for the plain sentences of a draft. A draft that does not validate answers 422 with one entry per bad field; that is a normal
 * outcome here, so it is returned instead of thrown (and no error toast is shown). Other failures throw.
 */
export async function checkDraft(body: PolicyBody, signal: AbortSignal): Promise<DraftCheck> {
  const res = await fetch(`${API}${GOV_API}/plain-summary`, {
    method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ body }), signal, credentials: "include",
  });
  const json: unknown = await res.json().catch(() => null);
  if (res.ok) return { summary: (json as SummaryOut).summary, errors: null };
  const detail = (json as { detail?: unknown } | null)?.detail;
  const errors = res.status === 422 ? fieldErrors(detail) : null;
  if (errors) return { summary: null, errors };
  throw new Error(typeof detail === "string" ? detail : `The server answered ${res.status}.`);
}

/** Download a template as a YAML file (the export endpoint answers a document with a file name). */
export async function downloadTemplate(id: string, version?: number): Promise<void> {
  const q = version ? `?version=${version}` : "";
  const res = await fetch(`${API}${GOV_API}/templates/${encodeURIComponent(id)}/export${q}`, { credentials: "include" });
  if (!res.ok) {
    const json: { detail?: unknown } | null = await res.json().catch(() => null);
    throw new Error(typeof json?.detail === "string" ? json.detail : `Export failed (${res.status}).`);
  }
  const header = res.headers.get("content-disposition") ?? "";
  const name = /filename="([^"]+)"/.exec(header)?.[1] ?? "template.yaml";
  const url = URL.createObjectURL(await res.blob());
  const a = document.createElement("a");
  a.href = url;
  a.download = name;
  a.click();
  URL.revokeObjectURL(url);
}

/** Dotted-path errors keyed for quick lookup. */
export function errorMap(errors: FieldError[] | null): Map<string, string> {
  const m = new Map<string, string>();
  for (const e of errors ?? []) if (!m.has(e.path)) m.set(e.path, e.msg);
  return m;
}
