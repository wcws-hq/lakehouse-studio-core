// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useState } from "react";
import { ChevronDown, Copy } from "lucide-react";
import { api } from "@/app/lib";
import { Button, Dialog, IconButton, Menu, Tabs, copyText } from "@/components/shell";
import type { GatewayStatus } from "../types";
import { GENERATORS, KEY_ENV, type CodeLang } from "./code";

const LABEL: Record<CodeLang, string> = { curl: "curl", python: "Python", javascript: "JavaScript" };
const TITLE: Record<CodeLang, string> = { curl: "Curl", python: "Python", javascript: "JavaScript" };

function CodeDialog({ initial, body, onClose }: { initial: CodeLang; body: () => Record<string, unknown>; onClose: () => void }) {
  const [lang, setLang] = useState<CodeLang>(initial);
  const [base, setBase] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    api<GatewayStatus>("/api/gateway/status").then((s) => setBase(s.base_url)).catch((e: Error) => setError(e.message));
  }, []);

  const code = base ? GENERATORS[lang](base, body()) : "";
  const copy = () => { void copyText(code, "Code"); };
  return (
    <Dialog title="Code examples" description="Call this panel's model from your own code through AI Gateway." onClose={onClose} width={800}>
      <div className="flex flex-col gap-4">
        <Tabs<CodeLang> value={lang} onChange={setLang} tabs={(Object.keys(LABEL) as CodeLang[]).map((l) => ({ value: l, label: LABEL[l] }))} />
        {error ? <div className="text-[var(--err)]">Could not read the gateway address: {error}</div> : (
          <div className="overflow-hidden rounded-lg border border-[var(--line)] bg-[var(--surface-1)]">
            <div className="flex h-9 items-center justify-between px-4"><span>{TITLE[lang]}</span>
              <IconButton size="sm" label="Copy" icon={<Copy />} onClick={copy} disabled={!code} />
            </div>
            <pre className="mono max-h-[420px] overflow-auto px-4 pb-4 text-[13px] leading-5">{base ? code : "Loading..."}</pre>
          </div>
        )}
        <p className="text-[12px] leading-4 text-[var(--muted)]">
          Create a key under AI Gateway, Keys, and export it as <code className="mono">{KEY_ENV}</code>. The snippet never contains a real key.
          Built-in tools are only described here: your code has to run them and send the results back.
        </p>
      </div>
    </Dialog>
  );
}

/** "Get code" button with its curl, Python and JavaScript menu. `body` builds the request when a snippet is shown, so it always reflects the panel's current state. */
export default function GetCode({ body }: { body: () => Record<string, unknown> }) {
  const [lang, setLang] = useState<CodeLang | null>(null);
  return (
    <>
      <Menu align="start" trigger={<Button size="sm" iconRight={<ChevronDown />}>Get code</Button>}
        items={[
          { label: "Curl API", onSelect: () => setLang("curl") },
          { label: "Python API", onSelect: () => setLang("python") },
          { label: "JavaScript API", onSelect: () => setLang("javascript") },
        ]} />
      {lang && <CodeDialog initial={lang} body={body} onClose={() => setLang(null)} />}
    </>
  );
}
