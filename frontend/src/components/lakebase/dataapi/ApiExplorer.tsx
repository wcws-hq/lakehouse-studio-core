// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useMemo, useState } from "react";
import Link from "next/link";
import { ArrowLeft, Copy, Play } from "lucide-react";
import { API } from "@/app/lib";
import { fmtMs, useFetch } from "@/components/admin/ui";
import Notice from "@/components/compute/Notice";
import { Panel } from "@/components/compute/ui";
import { Badge, Button, EmptyState, Field, SearchInput, Select, Skeleton, TextArea, Input, copyText, toast, type BadgeTone } from "@/components/shell";
import { useInstance } from "../context";
import FetchNotice from "../FetchNotice";
import type { DataApiStatus, RolesInfo } from "./types";

type Param = { name?: string; in?: string; type?: string; required?: boolean; description?: string; $ref?: string; schema?: { $ref?: string } };
type Operation = { tags?: string[]; summary?: string; description?: string; parameters?: Param[] };
type Column = { type?: string; format?: string; description?: string };
type Definition = { properties?: Record<string, Column>; required?: string[] };
type Doc = { info?: { title?: string; version?: string }; paths: Record<string, Record<string, Operation>>; parameters?: Record<string, Param>; definitions?: Record<string, Definition> };

const METHODS = ["get", "post", "patch", "put", "delete"] as const;
const METHOD_TONE: Record<string, BadgeTone> = { get: "info", post: "ok", patch: "warn", put: "warn", delete: "err" };
const SEND_METHODS = ["GET", "POST", "PATCH", "PUT", "DELETE"];
const DEFAULT_LIMIT = 10;
const MAX_SHOWN_CHARS = 200_000;
const MARKUP = /<[^>]*>/g; // PostgREST puts tags such as <pk/> in column descriptions
const PREFER_OPTIONS = [
  { value: "", label: "No Prefer header" },
  { value: "return=representation", label: "return=representation (send the rows back)" },
  { value: "return=headers-only", label: "return=headers-only (Location only)" },
  { value: "count=exact", label: "count=exact (total in Content-Range)" },
];
const OPERATORS: [string, string, string][] = [
  ["eq, neq", "Equal, not equal", "status=eq.paid"],
  ["gt, gte, lt, lte", "Greater, at least, less, at most", "amount=gte.100"],
  ["like, ilike", "Pattern match (* is the wildcard); ilike ignores case", "name=ilike.*smith*"],
  ["in", "One of a list", "id=in.(1,2,3)"],
  ["is", "null, true or false", "deleted_at=is.null"],
  ["cs, cd", "Array or JSON contains, is contained by", "tags=cs.{red,blue}"],
  ["fts", "Full-text search", "body=fts.hello"],
  ["not.", "Negates any operator", "status=not.eq.paid"],
  ["or=(...)", "Either condition", "or=(age.lt.18,age.gt.65)"],
  ["select", "Columns to return, with related tables", "select=id,name"],
  ["order", "Sort; add .desc, .nullsfirst", "order=created_at.desc"],
  ["limit, offset", "Page through rows", "limit=20&offset=40"],
];

function resolve(doc: Doc, p: Param): Param {
  const name = p.$ref?.replace("#/parameters/", "");
  return name && doc.parameters?.[name] ? doc.parameters[name] : p;
}

function curlOf(url: string, method: string, prefer: string, body: string): string {
  const parts = [`curl -X ${method} '${url}'`, `-H "Authorization: Bearer $LAKEHOUSE_TOKEN"`];
  if (prefer) parts.push(`-H 'Prefer: ${prefer}'`);
  if (body) parts.push("-H 'Content-Type: application/json'", `-d '${body.replace(/'/g, "'\\''")}'`);
  return parts.join(" \\\n  ");
}

function prettyBody(text: string): string {
  const shown = text.length > MAX_SHOWN_CHARS ? `${text.slice(0, MAX_SHOWN_CHARS)}\n... shortened for display` : text;
  try { return JSON.stringify(JSON.parse(text), null, 2).slice(0, MAX_SHOWN_CHARS); } catch { return shown; }
}

type Result = { status: number; ok: boolean; ms: number; headers: [string, string][]; body: string };

/** Reads PostgREST's description of the API and lets a person try any call as themselves. */
export default function ApiExplorer() {
  const lb = useInstance();
  const base = `/api/lakebase/${lb.ref}`;
  const status = useFetch<DataApiStatus>(`${base}/data-api`);
  const roles = useFetch<RolesInfo>(`${base}/data-api/roles`);
  const summary = useFetch<{ state: string; available: boolean; detail: string }>(`${base}/data-api/summary`, 10000);
  const [role, setRole] = useState("");
  const [schema, setSchema] = useState("");
  const query = [role && `role=${encodeURIComponent(role)}`, schema && `schema=${encodeURIComponent(schema)}`].filter(Boolean).join("&");
  const running = summary.data?.state === "running";
  const docFetch = useFetch<Doc>(running ? `${base}/data-api/openapi${query ? `?${query}` : ""}` : null);
  const [filter, setFilter] = useState("");
  const [sel, setSel] = useState<{ path: string; method: string } | null>(null);
  const [method, setMethod] = useState("GET");
  const [path, setPath] = useState("");
  const [qs, setQs] = useState("");
  const [prefer, setPrefer] = useState("");
  const [body, setBody] = useState("");
  const [sending, setSending] = useState(false);
  const [result, setResult] = useState<Result | null>(null);
  const [sendError, setSendError] = useState<string | null>(null);
  const doc = docFetch.data;

  const groups = useMemo(() => {
    const out = new Map<string, { path: string; method: string; op: Operation }[]>();
    for (const [p, item] of Object.entries(doc?.paths ?? {})) {
      if (p === "/" || (filter && !p.toLowerCase().includes(filter.toLowerCase()))) continue;
      for (const m of METHODS) {
        const op = item[m];
        if (op) out.set(op.tags?.[0] ?? "other", [...(out.get(op.tags?.[0] ?? "other") ?? []), { path: p, method: m, op }]);
      }
    }
    return [...out.entries()].sort(([a], [b]) => a.localeCompare(b));
  }, [doc, filter]);

  const pick = (p: string, m: string) => {
    const tag = doc?.paths[p]?.[m]?.tags?.[0];
    const columns = Object.keys(doc?.definitions?.[tag ?? ""]?.properties ?? {});
    setSel({ path: p, method: m });
    setMethod(m.toUpperCase());
    setPath(p.replace(/^\//, ""));
    setQs(m === "get" && !p.startsWith("/rpc/") ? `limit=${DEFAULT_LIMIT}` : "");
    setPrefer(m === "post" || m === "patch" ? "return=representation" : "");
    setBody(m === "post" ? JSON.stringify(Object.fromEntries((columns.length ? columns : ["column"]).map((c) => [c, null])), null, 2) : m === "patch" ? JSON.stringify({ [columns[0] ?? "column"]: null }, null, 2) : "");
    setResult(null);
    setSendError(null);
  };

  const url = `${API}${base}/rest/${path}${qs ? `?${qs}` : ""}`;
  const withBody = method === "POST" || method === "PATCH" || method === "PUT";
  const send = async () => {
    if (sending) return;
    setSending(true);
    setSendError(null);
    const started = performance.now();
    try {
      const res = await fetch(url, { method, headers: { ...(prefer ? { Prefer: prefer } : {}), ...(withBody && body ? { "Content-Type": "application/json" } : {}) }, body: withBody && body ? body : undefined });
      const text = await res.text();
      setResult({ status: res.status, ok: res.ok, ms: Math.round(performance.now() - started), headers: [...res.headers.entries()].sort(([a], [b]) => a.localeCompare(b)), body: prettyBody(text) });
    } catch {
      setResult(null);
      setSendError("The request did not reach the API. Check your connection and that the API is running.");
    } finally {
      setSending(false);
    }
  };

  const selOp = sel ? doc?.paths[sel.path]?.[sel.method] : undefined;
  const tag = selOp?.tags?.[0];
  const definition = tag ? doc?.definitions?.[tag] : undefined;
  const params = (selOp?.parameters ?? []).map((p) => resolve(doc ?? { paths: {} }, p)).filter((p) => p.in !== "body" && p.name && !p.name.startsWith("Prefer") && p.name !== "Range" && p.name !== "Range-Unit");
  const exposed = status.data?.settings.exposed_schemas ?? [];

  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap items-center gap-3">
        <Button href="/compute/postgres/data-api" variant="ghost" icon={<ArrowLeft />}>Data API</Button>
        <h2 className="flex-1 text-[16px] font-semibold">API explorer</h2>
        {summary.data && <Badge tone={running ? "ok" : "warn"} dot>{running ? "Running" : summary.data.state.replace(/_/g, " ")}</Badge>}
      </div>
      <FetchNotice error={summary.error} stale={summary.data != null} what="the Data API state" onRetry={summary.reload} />
      <FetchNotice error={status.error ?? roles.error} stale={status.data != null && roles.data != null} what="the Data API settings and roles" onRetry={() => { status.reload(); roles.reload(); }} />
      {summary.data && !running && <Notice tone="warn">{summary.data.detail} Go to the <Link href="/compute/postgres/data-api" className="text-[var(--link)] hover:underline">Data API tab</Link> to turn it on.</Notice>}

      {running && (
        <>
          <div className="flex flex-wrap items-end gap-3">
            <Field label="Show what this role can reach" className="min-w-[240px]">
              <Select aria-label="View as role" value={role} onChange={setRole}
                options={[{ value: "", label: "My own role" }, ...(roles.data?.roles ?? []).map((r) => ({ value: r.pg_role, label: r.name, description: r.pg_role }))]} />
            </Field>
            {exposed.length > 1 && (
              <Field label="Schema" className="min-w-[200px]">
                <Select aria-label="Schema" value={schema || exposed[0]} onChange={setSchema} options={exposed.map((s) => ({ value: s, label: s }))} />
              </Field>
            )}
            <p className="pb-1.5 text-[12px] text-[var(--muted)]">The list shows what PostgreSQL lets that role touch. Try it always runs as you.</p>
          </div>
          <FetchNotice error={docFetch.error} stale={docFetch.data != null} what="the endpoint list" onRetry={docFetch.reload} />
          {!doc && !docFetch.error && <div role="status" aria-label="Loading" className="grid gap-4 lg:grid-cols-[320px_1fr]"><Skeleton className="h-64 w-full" /><Skeleton className="h-64 w-full" /></div>}
          {doc && (
            <div className="grid min-w-0 gap-4 lg:grid-cols-[320px_minmax(0,1fr)]">
              <Panel title="Endpoints" description={doc.info?.version ? `PostgREST ${doc.info.version}` : undefined} bodyClassName="p-3">
                <SearchInput value={filter} onValueChange={setFilter} placeholder="Filter paths" wrapperClassName="w-full" aria-label="Filter paths" />
                <div className="mt-3 flex max-h-[560px] flex-col gap-3 overflow-auto">
                  {groups.length === 0 && <EmptyState compact art="data" title="Nothing here" description="This role cannot reach any table or function yet. Enable one on the Data API tab." />}
                  {groups.map(([name, ops]) => (
                    <div key={name}>
                      <div className="mb-1 text-[12px] font-semibold text-[var(--muted)]">{name}</div>
                      <ul className="flex flex-col gap-0.5">
                        {ops.map((o) => (
                          <li key={`${o.method} ${o.path}`}>
                            <button type="button" onClick={() => pick(o.path, o.method)} aria-pressed={sel?.path === o.path && sel.method === o.method}
                              className="flex w-full cursor-pointer items-center gap-2 rounded px-2 py-1 text-left hover:bg-[var(--hover)] aria-pressed:bg-[var(--selected)]">
                              <Badge tone={METHOD_TONE[o.method] ?? "neutral"} className="w-14 justify-center uppercase">{o.method}</Badge>
                              <span className="mono truncate text-[12px]">{o.path}</span>
                            </button>
                          </li>
                        ))}
                      </ul>
                    </div>
                  ))}
                </div>
              </Panel>

              <div className="flex min-w-0 flex-col gap-4">
                {!sel ? (
                  <Panel title="Pick an endpoint"><EmptyState compact art="data" title="No endpoint selected" description="Choose one on the left to read its parameters and try it." /></Panel>
                ) : (
                  <>
                    <Panel title={<span className="flex items-center gap-2"><Badge tone={METHOD_TONE[sel.method] ?? "neutral"} className="uppercase">{sel.method}</Badge><span className="mono">{sel.path}</span></span>}
                      description={selOp?.summary ?? selOp?.description}>
                      {params.length > 0 && (
                        <div className="mb-4 overflow-x-auto">
                          <table className="w-full text-[13px]">
                            <thead><tr className="border-b border-[var(--line)] text-left text-[12px] text-[var(--muted)]"><th className="py-1.5 pr-3 font-semibold">Parameter</th><th className="pr-3 font-semibold">In</th><th className="pr-3 font-semibold">Type</th><th className="font-semibold">Description</th></tr></thead>
                            <tbody>
                              {params.map((p) => (
                                <tr key={`${p.in}${p.name}`} className="border-b border-[var(--divider)] align-top last:border-0">
                                  <td className="mono py-1.5 pr-3 text-[12px]">{p.name}{p.required && <span className="text-[var(--err)]"> *</span>}</td>
                                  <td className="pr-3">{p.in}</td><td className="pr-3">{p.type ?? "string"}</td><td className="text-[var(--muted)]">{(p.description ?? "").replace(MARKUP, "")}</td>
                                </tr>
                              ))}
                            </tbody>
                          </table>
                        </div>
                      )}
                      {definition?.properties && (
                        <div className="overflow-x-auto">
                          <div className="mb-1 text-[12px] font-semibold text-[var(--muted)]">Columns</div>
                          <table className="w-full text-[13px]">
                            <tbody>
                              {Object.entries(definition.properties).map(([c, col]) => (
                                <tr key={c} className="border-b border-[var(--divider)] last:border-0">
                                  <td className="mono py-1 pr-3 text-[12px]">{c}{definition.required?.includes(c) && <span className="text-[var(--err)]"> *</span>}</td>
                                  <td className="pr-3">{col.format ?? col.type ?? ""}</td><td className="text-[var(--muted)]">{(col.description ?? "").replace(MARKUP, "")}</td>
                                </tr>
                              ))}
                            </tbody>
                          </table>
                        </div>
                      )}
                    </Panel>

                    <Panel title="Try it" description="Sends the request through the workspace proxy with your sign-in, so you get the rows your own role is allowed to see.">
                      <div className="flex flex-col gap-3">
                        <div className="grid gap-3 sm:grid-cols-[140px_minmax(0,1fr)]">
                          <Field label="Method"><Select aria-label="Method" value={method} onChange={setMethod} options={SEND_METHODS.map((m) => ({ value: m, label: m }))} /></Field>
                          <Field label="Path"><Input value={path} onChange={(e) => setPath(e.target.value)} spellCheck={false} autoComplete="off" className="mono" wrapperClassName="w-full" /></Field>
                        </div>
                        <Field label="Query" hint="Filters, select, order, limit. Example: status=eq.paid&order=id.desc&limit=5"><Input value={qs} onChange={(e) => setQs(e.target.value)} spellCheck={false} autoComplete="off" className="mono" wrapperClassName="w-full" /></Field>
                        <Field label="Prefer"><Select aria-label="Prefer" value={prefer} onChange={setPrefer} options={PREFER_OPTIONS} /></Field>
                        {withBody && <Field label="JSON body"><TextArea className="mono min-h-[120px]" value={body} onChange={(e) => setBody(e.target.value)} spellCheck={false} /></Field>}
                        <div className="flex flex-wrap items-center gap-2">
                          <Button variant="primary" icon={<Play />} loading={sending} onClick={send}>Send</Button>
                          <Button icon={<Copy />} onClick={() => void copyText(curlOf(url, method, prefer, withBody ? body : ""), "curl command")}>Copy as curl</Button>
                          <span className="mono min-w-0 flex-1 truncate text-[12px] text-[var(--muted)]" title={url}>{url}</span>
                        </div>
                        {sendError && <Notice>{sendError}</Notice>}
                        {result && (
                          <div className="flex flex-col gap-2" aria-live="polite">
                            <div className="flex flex-wrap items-center gap-3">
                              <Badge tone={result.ok ? "ok" : "err"} dot>{result.status}</Badge>
                              <span className="text-[12px] text-[var(--muted)] tnum">{fmtMs(result.ms)}</span>
                              <span className="flex-1" />
                              <Button size="sm" icon={<Copy />} onClick={() => void copyText(result.body, "Response body")}>Copy body</Button>
                              <Button size="sm" icon={<Copy />} onClick={() => void copyText(result.headers.map(([k, v]) => `${k}: ${v}`).join("\n"), "Response headers")}>Copy headers</Button>
                            </div>
                            <details className="rounded-lg border border-[var(--line)] px-3 py-1.5">
                              <summary className="cursor-pointer text-[13px] font-medium">Headers ({result.headers.length})</summary>
                              <dl className="mt-1 divide-y divide-[var(--divider)]">
                                {result.headers.map(([k, v]) => <div key={k} className="flex gap-3 py-1"><dt className="mono w-44 shrink-0 text-[12px]">{k}</dt><dd className="mono break-all text-[12px] text-[var(--muted)]">{v}</dd></div>)}
                              </dl>
                            </details>
                            <pre className="mono max-h-[420px] overflow-auto whitespace-pre-wrap break-all rounded-lg border border-[var(--control-border)] bg-[var(--surface-1)] p-3 text-[12px] leading-[18px]">{result.body || "(empty body)"}</pre>
                            {result.status === 403 && <p className="text-[12px] text-[var(--muted)]">403 from PostgreSQL means your role has no privilege on that table or row-level security rejected the change.</p>}
                          </div>
                        )}
                      </div>
                    </Panel>
                  </>
                )}

                <Panel title="Filter operators" description="Add these to the query. A column name, then an operator, a dot and the value.">
                  <div className="overflow-x-auto">
                    <table className="w-full text-[13px]">
                      <tbody>
                        {OPERATORS.map(([op, what, example]) => (
                          <tr key={op} className="border-b border-[var(--divider)] last:border-0">
                            <td className="mono py-1.5 pr-3 text-[12px]">{op}</td><td className="pr-3">{what}</td>
                            <td><button type="button" className="mono cursor-pointer text-[12px] text-[var(--link)] hover:underline" title="Use in the query" onClick={() => { setQs(example); toast.info("Added to the query"); }}>{example}</button></td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </Panel>
              </div>
            </div>
          )}
        </>
      )}
    </div>
  );
}
