// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useRef, useState } from "react";
import { ImagePlus, Trash2, Upload } from "lucide-react";
import { API } from "@/app/lib";
import { Button, Spinner, toast } from "@/components/shell";
import { apiUrl } from "./ui";
import type { LogoState } from "./types";

const TYPES = ["image/png", "image/jpeg", "image/webp"];
const MAX_BYTES = 1024 * 1024;

/** The server answers with FastAPI's `detail`: a sentence, or a list of violations. */
async function failure(res: Response): Promise<string> {
  const body: unknown = await res.json().catch(() => null);
  const detail = body && typeof body === "object" && "detail" in body ? body.detail : null;
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) {
    const msgs = detail.flatMap((d: unknown) => (d && typeof d === "object" && "msg" in d && typeof d.msg === "string" ? [d.msg] : []));
    if (msgs.length > 0) return msgs.join("; ");
  }
  return `The logo could not be saved (${res.status}).`;
}

/** Upload, preview and remove of the account logo. Each change is saved on the server right away. */
export default function LogoField({ logo, onChange }: { logo: LogoState; onChange: (next: LogoState) => void }) {
  const input = useRef<HTMLInputElement>(null);
  const [busy, setBusy] = useState<"upload" | "remove" | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [over, setOver] = useState(false);

  async function upload(file: File | undefined) {
    if (!file || busy) return;
    if (!TYPES.includes(file.type)) { setError("Use a PNG, JPEG or WebP image."); return; }
    if (file.size > MAX_BYTES) { setError("The logo is larger than 1 MiB. Choose a smaller file."); return; }
    setBusy("upload");
    setError(null);
    try {
      const form = new FormData();
      form.append("file", file);
      const res = await fetch(`${API}/api/account/branding/logo`, { method: "PUT", body: form, credentials: "include" });
      if (!res.ok) throw new Error(await failure(res));
      const next: LogoState = await res.json();
      onChange({ set: next.set, url: next.url ? `${next.url}${next.url.includes("?") ? "&" : "?"}t=${Date.now()}` : null, bytes: next.bytes });
      toast.success("Logo saved");
    } catch (e) {
      setError(e instanceof TypeError ? "Could not reach the Lakehouse Studio API. Check that it is running." : e instanceof SyntaxError ? "The API sent a reply that could not be read. Try again." : (e as Error).message);
    }
    setBusy(null);
  }

  async function remove() {
    if (busy) return;
    setBusy("remove");
    setError(null);
    try {
      const res = await fetch(`${API}/api/account/branding/logo`, { method: "DELETE", credentials: "include" });
      if (!res.ok) throw new Error(await failure(res));
      onChange({ set: false, url: null, bytes: 0 });
      toast.success("Logo removed");
    } catch (e) {
      setError(e instanceof TypeError ? "Could not reach the Lakehouse Studio API. Check that it is running." : (e as Error).message);
    }
    setBusy(null);
  }

  return (
    <div>
      <div className="font-medium">Logo</div>
      <div onDragOver={(e) => { e.preventDefault(); setOver(true); }} onDragLeave={() => setOver(false)}
        onDrop={(e) => { e.preventDefault(); setOver(false); void upload(e.dataTransfer.files[0]); }}
        className={`mt-1 flex items-center gap-4 rounded-lg border border-dashed p-3 transition-colors ${over ? "border-[var(--accent)] bg-[var(--accent-bg)]" : "border-[var(--control-border)] bg-[var(--surface-1)]"}`}>
        <span className="relative flex size-14 shrink-0 items-center justify-center overflow-hidden rounded-lg border border-[var(--line)] bg-[var(--surface-2)] text-[var(--muted)]">
          {logo.set && logo.url
            /* eslint-disable-next-line @next/next/no-img-element -- a small user-supplied logo from the API origin, nothing for next/image to optimize */
            ? <img src={apiUrl(logo.url)} alt="Current logo" className="size-full object-contain p-1.5" />
            : <ImagePlus size={20} aria-hidden />}
          {busy && <span className="absolute inset-0 flex items-center justify-center bg-[var(--overlay)]"><Spinner size={18} label={busy === "upload" ? "Uploading logo" : "Removing logo"} /></span>}
        </span>
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap gap-2">
            <Button icon={<Upload />} disabled={!!busy} onClick={() => input.current?.click()}>{logo.set ? "Replace logo" : "Upload logo"}</Button>
            {logo.set && <Button variant="ghost" icon={<Trash2 />} disabled={!!busy} onClick={remove}>Remove</Button>}
          </div>
          <p className="mt-1.5 text-[12px] text-[var(--muted)]">PNG, JPEG or WebP, up to 1 MiB. Drop a file here or choose one. It is resized to fit 512 px.</p>
        </div>
        <input ref={input} type="file" hidden accept={TYPES.join(",")} aria-label="Logo file" onChange={(e) => { void upload(e.target.files?.[0]); e.target.value = ""; }} />
      </div>
      <div aria-live="polite">{error && <p role="alert" className="mt-1.5 text-[12px] text-[var(--err)]">{error}</p>}</div>
    </div>
  );
}
