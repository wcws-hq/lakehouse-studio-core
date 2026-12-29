// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { Send } from "lucide-react";
import { API } from "@/app/lib";
import { Badge, Button, Dialog, Spinner, Tabs, TextArea, toast } from "@/components/shell";
import { CodeBlock, ErrorBox, useFetch } from "../ui";
import type { Endpoint } from "./types";
import { CopyIconButton, LifecycleButton, invocationsUrl } from "./shared";

type Result = { status: number; ms: number; body: string };
type Mode = "browser" | "curl" | "python";

/** The API refuses bodies above this size (routers/serving.py MAX_BODY); fail in the dialog instead of after the upload. */
const MAX_BODY_BYTES = 5_000_000;

const pretty = (text: string) => { try { return JSON.stringify(JSON.parse(text), null, 2); } catch { return text; } };

/** Python source for a JSON value. */
function pyLiteral(v: unknown, depth = 0): string {
  const pad = "  ".repeat(depth + 1);
  const end = "  ".repeat(depth);
  if (v === null) return "None";
  if (typeof v === "boolean") return v ? "True" : "False";
  if (typeof v !== "object") return JSON.stringify(v);
  if (Array.isArray(v)) return v.length ? `[\n${v.map((x) => pad + pyLiteral(x, depth + 1)).join(",\n")}\n${end}]` : "[]";
  const entries = Object.entries(v);
  return entries.length ? `{\n${entries.map(([k, x]) => `${pad}${JSON.stringify(k)}: ${pyLiteral(x, depth + 1)}`).join(",\n")}\n${end}}` : "{}";
}

function Snippet({ text, label, what }: { text: string; label: string; what: string }) {
  return (
    <div className="relative">
      <CodeBlock maxHeight={420}>{text}</CodeBlock>
      <div className="absolute right-2 top-2"><CopyIconButton text={text} label={label} what={what} /></div>
    </div>
  );
}

/** "Query endpoint" dialog: send a request from the browser, or copy the equivalent curl and Python code. */
export function QueryModal({ endpoint, onClose, onChanged }: { endpoint: Endpoint; onClose: () => void; onChanged: () => void }) {
  const base = `/api/serving/${encodeURIComponent(endpoint.name)}`;
  const example = useFetch<{ payload: unknown; source: string | null }>(`${base}/example`);
  const auth = useFetch<{ mode: string }>("/api/auth/status");
  const [mode, setMode] = useState<Mode>("browser");
  const [edited, setText] = useState<string | null>(null);
  const [sending, setSending] = useState(false);
  const [result, setResult] = useState<Result | null>(null);
  const url = invocationsUrl(endpoint);
  const exampleText = example.data?.payload != null ? JSON.stringify(example.data.payload, null, 2) : "";
  const text = edited ?? exampleText;
  const needsToken = auth.data?.mode === "enabled";

  let payload: unknown = null;
  let compact = text;
  try { payload = JSON.parse(text); compact = JSON.stringify(payload); } catch { /* snippets show the raw text until it parses */ }

  const curl = ["curl \\", "  -X POST \\", '  -H "Content-Type: application/json" \\', ...(needsToken ? ['  -H "Authorization: Bearer $LAKEHOUSE_TOKEN" \\'] : []),
    `  -d '${compact.replace(/'/g, "'\\''")}' \\`, `  ${url}`].join("\n");
  const python = [
    ...(needsToken ? ["import os"] : []), "import requests", "",
    ...(needsToken ? ["# Create a token under Settings > Developer > Access tokens", "TOKEN = os.environ['LAKEHOUSE_TOKEN']", ""] : []),
    `url = "${url}"`, `headers = {"Content-Type": "application/json"${needsToken ? ', "Authorization": f"Bearer {TOKEN}"' : ""}}`,
    `payload = ${payload == null ? compact : pyLiteral(payload)}`, "",
    "response = requests.post(url, headers=headers, json=payload)", "response.raise_for_status()", "print(response.json())",
  ].join("\n");

  async function send() {
    setResult(null);
    try { JSON.parse(text); } catch (e) { toast.error(`Request is not valid JSON: ${(e as Error).message}`); return; }
    if (new Blob([text]).size > MAX_BODY_BYTES) { toast.error("The request body is larger than 5 MB, which the endpoint does not accept."); return; }
    setSending(true);
    const t0 = performance.now();
    try {
      const res = await fetch(`${API}${base}/invocations`, { method: "POST", headers: { "content-type": "application/json" }, body: text });
      setResult({ status: res.status, ms: performance.now() - t0, body: await res.text() });
      onChanged();
    } catch (e) { toast.error(e); } finally { setSending(false); }
  }

  const ready = endpoint.status === "ready" || endpoint.status === "scaled_to_zero";
  return (
    <Dialog title="Query endpoint" description={<span className="mono text-[12px]">{endpoint.name}</span>} onClose={onClose} width={880}>
      <div className="space-y-4 pb-2">
        <Tabs tabs={[{ value: "browser", label: "Browser" }, { value: "curl", label: "Curl" }, { value: "python", label: "Python" }]} value={mode} onChange={setMode} />
        {!ready && (
          <div className="flex items-center gap-3 rounded-lg border border-[var(--accent-5-line)] bg-[var(--warn-bg)] px-3 py-2.5">
            {endpoint.status === "starting" && <Spinner />}
            <span className="flex-1">{endpoint.status === "starting" ? "The endpoint is starting. Loading the model can take up to a minute." : endpoint.status === "failed" ? "The endpoint failed to start. Check the Logs tab, then start it again." : "The endpoint is stopped. Start it to send requests."}</span>
            {endpoint.status !== "starting" && <LifecycleButton endpoint={endpoint} onDone={onChanged} />}
          </div>
        )}
        {endpoint.status === "scaled_to_zero" && <div className="text-[var(--muted)]">This endpoint is scaled to zero. The first request starts it and waits until it is ready.</div>}
        {example.error && <ErrorBox>{example.error}</ErrorBox>}
        {mode === "browser" && (
          <>
            <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
              <div>
                <div className="mb-1 flex items-center justify-between">
                  <label htmlFor="payload" className="font-semibold">Request</label>
                  <span className="text-[12px] text-[var(--muted)]">{example.data?.source ? `Example from ${example.data.source}` : example.data ? "No example available for this model" : ""}</span>
                </div>
                <TextArea id="payload" spellCheck={false} className="mono h-[320px] text-xs" value={text} onChange={(e) => setText(e.target.value)} />
              </div>
              <div>
                <div className="mb-1 flex items-center gap-3">
                  <span className="font-semibold">Response</span>
                  {result && <Badge tone={result.status < 400 ? "ok" : "err"}>HTTP {result.status}</Badge>}
                  {result && <span className="tnum text-[var(--muted)]">{result.ms.toFixed(0)} ms</span>}
                </div>
                <CodeBlock maxHeight={320} className="h-[320px]">{result ? pretty(result.body) : ""}</CodeBlock>
              </div>
            </div>
            <div className="flex gap-2">
              <Button variant="primary" icon={<Send />} onClick={send} loading={sending} disabled={!ready}>Send request</Button>
              <Button onClick={() => setText(null)} disabled={!exampleText}>Reset example</Button>
            </div>
          </>
        )}
        {mode === "curl" && <Snippet text={curl} label="Copy curl command" what="Command" />}
        {mode === "python" && <Snippet text={python} label="Copy Python code" what="Code" />}
      </div>
    </Dialog>
  );
}
