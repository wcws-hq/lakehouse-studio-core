// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useState } from "react";
import { ArrowLeft, FileText } from "lucide-react";
import { api } from "@/app/lib";
import { BrandMark } from "@/components/auth/BrandMark";
import { Badge } from "@/components/shell/Badge";
import { Button } from "@/components/shell/Button";
import { Dialog } from "@/components/shell/Dialog";
import { Skeleton, SkeletonText } from "@/components/shell/Skeleton";
import { Spinner } from "@/components/shell/Spinner";
import { LoggingNotice } from "@/components/diagnostics/LoggingNotice";

export type About = {
  name: string;
  version: string | null;
  copyright: string | null;
  license_name: string;
  license_id: string;
  documents: { id: string; title: string; available: boolean }[];
};

/** Version, copyright and license facts from GET /api/about (the first load is shared by every caller in the page). */
export function useAbout(): About | null {
  const [about, setAbout] = useState<About | null>(null);
  useEffect(() => {
    let live = true;
    api<About>("/api/about", { quiet: true }).then((r) => { if (live) setAbout(r); }).catch(() => {});
    return () => { live = false; };
  }, []);
  return about;
}

function DocumentView({ id, onBack }: { id: string; onBack: () => void }) {
  const [doc, setDoc] = useState<{ title: string; text: string } | null>(null);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    let live = true;
    api<{ title: string; text: string }>(`/api/about/documents/${id}`, { quiet: true }).then((r) => { if (live) setDoc(r); }).catch(() => { if (live) setFailed(true); });
    return () => { live = false; };
  }, [id]);
  return (
    <div className="flex flex-col gap-3">
      <div><Button size="sm" variant="ghost" icon={<ArrowLeft />} onClick={onBack}>Back</Button></div>
      {failed ? <p role="alert" className="text-[var(--err)]">This document is not available in this installation.</p>
        : !doc ? <div className="flex justify-center py-6"><Spinner /></div>
        : <>
          <h3 className="text-[13px] font-semibold">{doc.title}</h3>
          <pre className="max-h-[48vh] overflow-auto whitespace-pre-wrap rounded-md border border-[var(--line)] bg-[var(--surface-1)] p-3 font-mono text-[12px] leading-5 text-[var(--text)]">{doc.text}</pre>
        </>}
    </div>
  );
}

/** Product details and the license and notice texts that ship with the product. */
export function AboutDialog({ onClose }: { onClose: () => void }) {
  const about = useAbout();
  const [doc, setDoc] = useState<string | null>(null);
  return (
    <Dialog title="About Lakehouse Studio" onClose={onClose} width={560} footer={<Button onClick={onClose}>Close</Button>}>
      {doc ? <DocumentView id={doc} onBack={() => setDoc(null)} /> : !about ? <div className="flex flex-col gap-4 py-2"><Skeleton className="h-[82px] w-full rounded-xl" /><SkeletonText lines={3} /></div> : (
        <div className="flex flex-col gap-4">
          <div className="ls-aurora flex items-center gap-4 rounded-xl border border-[var(--line)] bg-[var(--surface-1)] p-4">
            <BrandMark size={48} glow />
            <div className="min-w-0">
              <div className="text-[18px] font-semibold leading-6 tracking-[-0.01em]">{about.name}</div>
              <div className="text-[var(--muted)]">{about.version ? `Version ${about.version}` : "Version unknown"}</div>
            </div>
          </div>
          {about.copyright && <p className="text-[var(--muted)]">{about.copyright}</p>}
          <div className="flex flex-col gap-1.5 rounded-xl border border-[var(--line)] bg-[var(--surface-1)] p-4">
            <div className="flex items-center gap-2"><span className="font-semibold">{about.license_name}</span><Badge tone="info">{about.license_id}</Badge></div>
            <p className="text-[var(--muted)]">You can self-host Lakehouse Studio Core for free. No license key is required.</p>
          </div>
          <div className="rounded-xl border border-[var(--line)] bg-[var(--surface-1)] p-4">
            <div className="mb-1 font-semibold">Built on open source</div>
            <p className="text-[var(--muted)]">
              Lakehouse Studio stands on the work of the open-source community. Thank you to every maintainer and contributor of the projects it
              is built with. Without their generosity this product would not exist. The full list is under Third-party licenses.
            </p>
          </div>
          <div className="rounded-xl border border-[var(--line)] bg-[var(--surface-1)] p-4">
            <div className="mb-1 font-semibold">Logging</div>
            <LoggingNotice className="text-[var(--muted)]" />
          </div>
          <div className="flex flex-wrap gap-2">
            {about.documents.filter((d) => d.available).map((d) => <Button key={d.id} icon={<FileText />} onClick={() => setDoc(d.id)}>{d.title}</Button>)}
          </div>
        </div>
      )}
    </Dialog>
  );
}

/** Quiet line at the foot of the sidebar: version and copyright, with a link that opens the About dialog. */
export function AboutFooter() {
  const about = useAbout();
  const [open, setOpen] = useState(false);
  if (!about) return null;
  return (
    <div className="mt-auto shrink-0 border-t border-[var(--divider)] px-2 pb-1 pt-3 text-[11px] leading-4 text-[var(--faint)]">
      {about.copyright && <div>{about.copyright.replace("Copyright (c)", "\u00a9")}</div>}
      <button type="button" onClick={() => setOpen(true)} className="mt-0.5 cursor-pointer text-left text-[var(--muted)] hover:text-[var(--text)] hover:underline">
        {about.version ? `Version ${about.version}` : "About"}, license and notices
      </button>
      {open && <AboutDialog onClose={() => setOpen(false)} />}
    </div>
  );
}
