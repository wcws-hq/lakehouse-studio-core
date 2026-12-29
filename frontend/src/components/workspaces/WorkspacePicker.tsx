// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Landmark, ArrowRight } from "lucide-react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "@/app/lib";
import AuthShell from "@/components/auth/AuthShell";
import { AuthAlert } from "@/components/auth/AuthAlert";
import { safeNext } from "@/components/auth/next";
import { useAuth } from "@/components/auth/session";
import { Check } from "@/components/admin/ui";
import { EmptyState, IconTile, Skeleton, toast } from "@/components/shell";
import WorkspaceCard, { blockedReason } from "./WorkspaceCard";
import type { PickerData } from "./types";

const AUTO_KEY = "ls-workspace-auto";
const AUTO_WINDOW_MS = 15_000;

/** True when the picker already auto-continued a moment ago: a second pass means something sent the user back here, so show the list. */
function autoRecently(): boolean {
  try {
    const at = Number(window.sessionStorage.getItem(AUTO_KEY) ?? "0");
    return Date.now() - at < AUTO_WINDOW_MS;
  } catch { return false; }
}
function markAuto() {
  try { window.sessionStorage.setItem(AUTO_KEY, String(Date.now())); } catch { /* private mode: the time window guard is best effort */ }
}

function CardSkeleton() {
  return (
    <div role="status" aria-label="Loading workspaces" className="flex flex-col gap-3">
      {[0, 1, 2].map((i) => (
        <div key={i} className="flex min-h-[88px] items-start gap-3 rounded-xl border border-[var(--line)] bg-[var(--panel)] py-4 pl-5 pr-4">
          <Skeleton className="mt-1.5 size-2.5 rounded-full" />
          <div className="flex flex-1 flex-col gap-2"><Skeleton className="h-4 w-40" /><Skeleton className="h-3 w-3/4" /><Skeleton className="h-5 w-32" /></div>
        </div>
      ))}
    </div>
  );
}

/** Interstitial and picker shown after sign-in when a person can open more than one workspace (or asked to switch). */
export default function WorkspacePicker() {
  const router = useRouter();
  const params = useSearchParams();
  const { status, signOut } = useAuth();
  const next = safeNext(params.get("next"));
  const choose = params.get("choose") === "1";
  const [data, setData] = useState<PickerData | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [opening, setOpening] = useState<string | null>(null);
  const [auto, setAuto] = useState(false);
  const [openError, setOpenError] = useState<string | null>(null);
  const [remember, setRemember] = useState(false);
  const started = useRef(false);

  const enter = useCallback(async (slug: string, existingDefault: string | null, rememberChoice: boolean) => {
    setOpening(slug);
    setOpenError(null);
    try {
      await api("/api/environments/switch", { method: "POST", quiet: true, body: JSON.stringify({ slug }) });
      if (rememberChoice && existingDefault !== slug) await api("/api/auth/workspaces/default", { method: "PUT", quiet: true, body: JSON.stringify({ slug }) });
      else if (!rememberChoice && existingDefault) await api("/api/auth/workspaces/default", { method: "PUT", quiet: true, body: JSON.stringify({ slug: null }) });
      router.replace(next);
    } catch (e) {
      setOpenError(e instanceof Error ? e.message : String(e));
      setOpening(null);
      setAuto(false);
    }
  }, [router, next]);

  useEffect(() => {
    if (started.current) return;
    started.current = true;
    api<PickerData>("/api/auth/workspaces", { quiet: true }).then((d) => {
      if (!d.managed) { router.replace(next); return; }
      setData(d);
      setRemember(d.default_slug !== null);
      const slug = d.default_slug ?? d.current_slug;
      const target = d.items.find((w) => w.slug === slug);
      if (!choose && !d.needs_choice && target && !blockedReason(target) && !autoRecently()) {
        markAuto();
        setAuto(true);
        void enter(target.slug, d.default_slug, d.default_slug !== null);
      }
    }, (e: unknown) => setError(e instanceof Error ? e.message : String(e)));
  }, [choose, enter, router, next]);

  async function makeDefault(slug: string) {
    try {
      await api("/api/auth/workspaces/default", { method: "PUT", quiet: true, body: JSON.stringify({ slug }) });
      setData((d) => (d ? { ...d, default_slug: slug, items: d.items.map((w) => ({ ...w, is_default: w.slug === slug })) } : d));
      setRemember(true);
      toast.success("Default workspace saved");
    } catch (e) {
      toast.error(e);
    }
  }

  const name = status.user?.display_name || status.user?.username || "";
  const subtitle = (
    <>
      Signed in as <strong className="font-medium text-[var(--text)]">{name}</strong>.{" "}
      <button type="button" className="cursor-pointer text-[var(--link)] underline-offset-2 hover:underline" onClick={() => { void signOut(); }}>Not you? Sign out</button>
    </>
  );
  const empty = data !== null && data.items.length === 0;
  const contacts = data?.contacts ?? [];

  return (
    <AuthShell size="lg" title="Choose a workspace" subtitle={subtitle}>
      <div className="flex flex-col gap-4 text-[13px]">
        {error && <AuthAlert>{error}</AuthAlert>}
        {openError && <AuthAlert>{openError}</AuthAlert>}
        {!data && !error && <CardSkeleton />}
        {auto && data && <AuthAlert tone="info">Opening your workspace...</AuthAlert>}
        {data && !empty && (
          <ul aria-label="Workspaces" className="flex flex-col gap-3">
            {data.items.map((w) => (
              <WorkspaceCard key={w.slug} workspace={w} busy={opening === w.slug} locked={opening !== null}
                onOpen={() => { void enter(w.slug, data.default_slug, remember); }} onMakeDefault={() => { void makeDefault(w.slug); }} />
            ))}
          </ul>
        )}
        {empty && (
          <EmptyState compact art="list" title="No workspaces yet"
            description={<>
              You do not have access to any workspace. Ask an account admin to add you.
              {contacts.length > 0 && <> Account admins: {contacts.map((c) => c.display_name || c.username).join(", ")}.</>}
              {data?.support_contact && <> Support: {data.support_contact}.</>}
            </>} />
        )}
        {data?.account_admin && (
          <Link href="/account" className="group flex min-h-[64px] items-center gap-3 rounded-xl border border-dashed border-[var(--line-strong)] bg-[var(--surface-1)] px-5 py-3 outline-none hover:border-[var(--accent)] focus-visible:border-[var(--accent)] focus-visible:shadow-[0_0_0_3px_var(--ring)]">
            <IconTile icon={<Landmark />} hue="blue" />
            <span className="min-w-0 flex-1">
              <span className="block text-[14px] font-semibold">Account console</span>
              <span className="block text-[13px] text-[var(--muted)]">Workspaces, users, security and branding for the whole account.</span>
            </span>
            <ArrowRight size={16} aria-hidden className="text-[var(--muted)]" />
          </Link>
        )}
        {data && !empty && (
          <div className="pt-1">
            <Check checked={remember} onChange={setRemember} disabled={opening !== null}>Remember my choice and skip this page next time</Check>
          </div>
        )}
      </div>
    </AuthShell>
  );
}
