// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import Link from "next/link";
import { COPYRIGHT_OWNER, COPYRIGHT_YEAR } from "@/lib/brand";
import { ForewardenWordmark } from "./ForewardenMark";
import { SITE } from "./content";

const LINK = "inline-flex min-h-10 items-center rounded-md text-[15px] text-[var(--muted)] hover:text-[var(--text)] hover:underline";

/*
 * Links: only pages that anyone may open. The Help center needs a session, so it is not linked, and the terms and privacy links of the sign-in page come from
 * the account's branding, which only the API can tell and this page does not call; both stay out until there is a public source for them.
 */
export default function SiteFooter() {
  return (
    <footer className="border-t border-[var(--divider)] pb-10 pt-14">
      <div className="fw-wrap grid grid-cols-1 gap-10 md:grid-cols-[minmax(0,5fr)_minmax(0,3fr)_minmax(0,3fr)]">
        <div>
          <ForewardenWordmark size={30} />
          <p className="mt-4 max-w-[22rem] text-[15px] leading-[1.65] text-[var(--muted)]">{SITE.product} is a self-hosted data workspace by {SITE.organization}. {SITE.tagline}</p>
        </div>
        <nav aria-label="Page sections">
          <p className="text-[13px] font-medium uppercase tracking-[0.14em] text-[var(--faint)]">Explore</p>
          <ul className="mt-3 list-none p-0">
            <li><a href="#features" className={LINK}>Features</a></li>
            <li><a href="#security" className={LINK}>Security</a></li>
            <li><a href="#how-it-works" className={LINK}>How it works</a></li>
            <li><a href="#faq" className={LINK}>Questions</a></li>
          </ul>
        </nav>
        <nav aria-label="Account">
          <p className="text-[13px] font-medium uppercase tracking-[0.14em] text-[var(--faint)]">Get in</p>
          <ul className="mt-3 list-none p-0">
            <li><a href="#request-access" className={LINK}>Request access</a></li>
            <li><Link href="/login" className={LINK}>Sign in</Link></li>
          </ul>
        </nav>
      </div>
      <div className="fw-wrap mt-12">
        <p className="border-t border-[var(--divider)] pt-6 text-[13px] leading-5 text-[var(--faint)]">&copy; {COPYRIGHT_YEAR} {COPYRIGHT_OWNER}. Apache-2.0</p>
      </div>
    </footer>
  );
}
