// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import Link from "next/link";
import { ArrowUpRight } from "lucide-react";
import HeroStage from "./HeroStage";
import { SqlMock, VyxPermissionCard } from "./Mocks";
import { SITE } from "./content";

const TAGLINE = ["Your Data.", "On Your Terms.", "On Your Premises."] as const;

export default function Hero() {
  return (
    <HeroStage
      card={<SqlMock />}
      floating={<VyxPermissionCard />}
      copy={(
        <div className="max-w-[600px]">
          <p className="inline-flex items-center gap-2 rounded-full border border-[var(--line-strong)] bg-[var(--surface-2)] px-3.5 py-1.5 text-[11px] font-medium uppercase leading-4 tracking-[0.18em] text-[var(--muted)]">
            <span aria-hidden className="size-1.5 rounded-full bg-[var(--accent-4)]" />
            {SITE.organization} presents {SITE.product}
          </p>
          <h1 id="fw-hero-title" className="mt-7 text-[44px] font-semibold leading-[1.04] tracking-[-0.045em] sm:text-[60px] lg:text-[64px]" aria-label={TAGLINE.join(" ")}>
            {TAGLINE.map((line, i) => (
              <span key={line} aria-hidden className={`block ${i === 1 ? "ls-gradient-text" : ""}`}>{line}</span>
            ))}
          </h1>
          <p className="mt-6 max-w-[34rem] text-[18px] leading-[1.6] text-[var(--muted)]">
            {SITE.product} gives your team SQL, notebooks, dbt, jobs, dashboards and an AI assistant in one workspace that runs on servers you control.
          </p>
          <div className="mt-9 flex flex-wrap items-center gap-3">
            <a href="#request-access" className="fw-btn ls-primary">
              Request access
              <span className="fw-btn-icon"><ArrowUpRight size={18} strokeWidth={1.75} aria-hidden /></span>
            </a>
            <Link href="/login" className="fw-btn fw-btn-quiet">Sign in</Link>
          </div>
          <p className="mt-6 text-[14px] leading-6 text-[var(--muted)]">Access is by invitation. An administrator reviews every request.</p>
        </div>
      )}
    />
  );
}
