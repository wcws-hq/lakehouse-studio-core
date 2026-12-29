// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useContext, type ReactNode } from "react";
import { Database, ShieldCheck, Sparkles } from "lucide-react";
import { AI_NAME, COPYRIGHT_OWNER, COPYRIGHT_YEAR } from "@/lib/brand";
import { LoggingNotice } from "@/components/diagnostics/LoggingNotice";
import { BrandLogo, BrandWordmark } from "./BrandLogo";
import { FeatureCarousel } from "./FeatureCarousel";
import { AuthContext } from "./session";
import { brandStyle, useBranding, webUrl } from "./useBranding";

const CARD_WIDTH = { sm: 400, md: 480, lg: 640 } as const;

const SLOGAN = ["Your Data.", "On Your Terms.", "On Your Premises."];

const VALUE_POINTS = [
  { icon: ShieldCheck, text: "Access control, audit logs and lineage on every asset" },
  { icon: Database, text: "Open table formats you can query with SQL or code" },
  { icon: Sparkles, text: `${AI_NAME}, an assistant that works inside your permissions` },
];

function Aurora({ className }: { className?: string }) {
  return (
    <div aria-hidden className={`ls-auth-aurora ${className ?? ""}`}>
      <span className="ls-auth-blob ls-auth-blob-1" />
      <span className="ls-auth-blob ls-auth-blob-2" />
      <span className="ls-auth-blob ls-auth-blob-3" />
    </div>
  );
}

function BrandPanel() {
  const { org_name, welcome } = useBranding();
  return (
    <aside className="ls-auth-panel hidden w-[46%] min-w-[440px] max-w-[680px] shrink-0 flex-col justify-between gap-10 border-r border-[var(--divider)] p-12 lg:flex xl:p-16">
      <Aurora />
      <div className="flex items-center gap-3">
        <BrandLogo size={36} />
        <div className="min-w-0">
          <BrandWordmark className="block truncate text-[18px] font-semibold leading-6 tracking-[-0.02em]" />
          {org_name && <span className="block truncate text-[12px] leading-4 text-[var(--muted)]">{org_name}</span>}
        </div>
      </div>

      <div className="max-w-[500px]">
        <h2 className="text-balance text-[40px] font-semibold leading-[1.12] tracking-[-0.03em]" aria-label={SLOGAN.join(" ")}>
          {SLOGAN.map((line, i) => (
            <span key={line} aria-hidden className={`block ${i === 1 ? "bg-gradient-to-r from-[color-mix(in_srgb,var(--ls-auth-c1)_58%,var(--text))] to-[color-mix(in_srgb,var(--ls-auth-c2)_58%,var(--text))] bg-clip-text text-transparent" : ""}`}>{line}</span>
          ))}
        </h2>
        {welcome ? (
          <p className="mt-5 max-w-[460px] whitespace-pre-line break-words text-[15px] leading-6 text-[var(--muted)]">{welcome}</p>
        ) : (
          <ul className="mt-8 flex flex-col gap-3.5">
            {VALUE_POINTS.map(({ icon: Icon, text }) => (
              <li key={text} className="flex items-center gap-3 text-[14px] leading-5 text-[var(--muted)]">
                <span className="grid size-7 shrink-0 place-items-center rounded-lg border border-[var(--line)] bg-[color-mix(in_srgb,var(--ls-auth-c1)_12%,transparent)] text-[var(--text)]"><Icon size={14} aria-hidden /></span>
                {text}
              </li>
            ))}
          </ul>
        )}
      </div>

      <FeatureCarousel />
    </aside>
  );
}

function AuthFooter() {
  const { terms_url, privacy_url } = useBranding();
  const version = useContext(AuthContext)?.status.version;
  const terms = webUrl(terms_url);
  const privacy = webUrl(privacy_url);
  const link = "rounded-sm underline-offset-2 hover:text-[var(--text)] hover:underline";
  return (
    <footer className="flex flex-col items-center gap-1.5 px-6 pb-6 pt-2 text-center text-[12px] leading-5 text-[var(--faint)]">
      <div className="flex flex-wrap items-center justify-center gap-x-2.5 gap-y-1">
        <span>&copy; {COPYRIGHT_YEAR} {COPYRIGHT_OWNER}. Apache-2.0</span>
        {version && <><span aria-hidden>&middot;</span><span>Version {version}</span></>}
        {terms && <><span aria-hidden>&middot;</span><a href={terms} target="_blank" rel="noopener noreferrer" className={link}>Terms</a></>}
        {privacy && <><span aria-hidden>&middot;</span><a href={privacy} target="_blank" rel="noopener noreferrer" className={link}>Privacy</a></>}
      </div>
      <LoggingNotice className="max-w-[480px]" />
    </footer>
  );
}

/**
 * Full-page layout of every sign-in and account lifecycle page: a brand panel on the left (from lg), the form card on the right, and on small
 * screens a compact brand header above the card. Branding (logo, names, accent, welcome text, terms links) comes from the account via the auth status;
 * the accent colors the aurora and primary button. `size` is the card's maximum width (400, 480 or 640 px).
 */
export default function AuthShell({ title, subtitle, children, footer, size = "sm" }: { title: string; subtitle?: ReactNode; children: ReactNode; footer?: ReactNode; size?: "sm" | "md" | "lg" }) {
  const { accent } = useBranding();
  return (
    <div className="ls-auth-scope flex h-full min-h-0 flex-1 flex-col overflow-y-auto overflow-x-hidden bg-[var(--bg)] text-[13px] lg:flex-row lg:overflow-hidden" style={brandStyle(accent)}>
      <BrandPanel />
      <main className="ls-auth-halo relative isolate flex min-h-full min-w-0 flex-1 flex-col lg:min-h-0 lg:overflow-hidden">
        <Aurora className="ls-auth-aurora-top lg:hidden" />
        <div className="flex flex-col items-center gap-1 px-6 pt-8 lg:hidden">
          <div className="flex items-center justify-center gap-2.5 text-[17px] font-semibold tracking-[-0.02em]">
            <BrandLogo size={28} />
            <BrandWordmark className="truncate" />
          </div>
          <p className="text-center text-[12px] leading-4 text-[var(--muted)]">{SLOGAN.join(" ")}</p>
        </div>
        <div className="relative flex min-h-0 flex-1 flex-col">
          <div className="relative flex min-h-0 flex-1 flex-col lg:overflow-y-auto">
            <div className="flex flex-1 items-center justify-center px-4 pb-8 pt-8 sm:px-6 sm:pt-32 lg:pt-24">
              <div className="w-full" style={{ maxWidth: CARD_WIDTH[size] }}>
                <div className="ls-auth-card p-6 sm:p-9">
                  <h1 className="text-[22px] font-semibold leading-7 tracking-[-0.02em]">{title}</h1>
                  {subtitle && <div className="mt-1.5 text-[13px] leading-5 text-[var(--muted)]">{subtitle}</div>}
                  <div className="mt-6">{children}</div>
                </div>
                {footer && <div className="mt-5 text-center text-[13px] text-[var(--muted)]">{footer}</div>}
              </div>
            </div>
            <AuthFooter />
          </div>
        </div>
      </main>
    </div>
  );
}
