// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState, type FormEvent } from "react";
import { Button, Dialog, Field, Input } from "@/components/shell";
import { Notice } from "../ui";

/** The reason a text is not a web address the server may fetch, or null. Only http and https are accepted. */
function urlProblem(text: string): string | null {
  let url: URL;
  try {
    url = new URL(text);
  } catch {
    return "Enter a full web address, for example https://example.com/invoice.pdf";
  }
  return url.protocol === "http:" || url.protocol === "https:" ? null : "Only http and https addresses can be fetched.";
}

/**
 * Fetches one document from a URL (`POST /documents/register`, kind url). `register` resolves with the server's error message, or null on success, so
 * the dialog keeps the address and shows the answer in place when the server refuses it (blocked address, not a document, too large).
 */
export function UrlDialog({ canRun, register, onClose }: { canRun: boolean; register: (url: string) => Promise<string | null>; onClose: () => void }) {
  const [url, setUrl] = useState("");
  const [touched, setTouched] = useState(false);
  const [serverError, setServerError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const text = url.trim();
  const problem = text ? urlProblem(text) : "Enter the address of a document.";

  async function submit(e: FormEvent) {
    e.preventDefault();
    setTouched(true);
    if (problem || busy) return;
    setBusy(true);
    setServerError(null);
    const error = await register(text);
    if (error === null) { onClose(); return; }
    setServerError(error);
    setBusy(false);
  }

  return (
    <Dialog title="Add from a URL" width={520} onClose={() => { if (!busy) onClose(); }} description="The server downloads the file. Addresses on private networks are refused."
      footer={(
        <>
          <Button onClick={onClose} disabled={busy}>Cancel</Button>
          <Button variant="primary" type="submit" form="docintel-url-form" loading={busy} disabled={!canRun} title={canRun ? undefined : "Your role cannot add documents"}>Add document</Button>
        </>
      )}>
      <form id="docintel-url-form" onSubmit={submit} className="flex flex-col gap-3" noValidate>
        <Field label="Document URL" required error={touched ? problem : null}>
          <Input value={url} onChange={(e) => { setUrl(e.target.value); setServerError(null); }} onBlur={() => setTouched(true)} type="url" inputMode="url" autoComplete="off"
            placeholder="https://example.com/files/invoice.pdf" invalid={touched && !!problem} aria-label="Document URL" />
        </Field>
        {serverError && <Notice tone="err">{serverError}</Notice>}
      </form>
    </Dialog>
  );
}
