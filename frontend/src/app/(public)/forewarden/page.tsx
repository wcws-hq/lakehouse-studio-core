// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import type { Metadata } from "next";
import Features from "@/components/public/Features";
import Hero from "@/components/public/Hero";
import RequestAccess from "@/components/public/RequestAccess";
import { Faq, HowItWorks, OpenSource, Security } from "@/components/public/Sections";
import SiteFooter from "@/components/public/SiteFooter";
import SiteNav from "@/components/public/SiteNav";
import Stats from "@/components/public/Stats";
import Reveal from "@/components/public/Reveal";
import { SITE } from "@/components/public/content";
import { siteUrl } from "@/lib/site";

const site = siteUrl();

// The landing page is served at both / (for visitors without a session) and /forewarden; the canonical address is the short one.
export const metadata: Metadata = {
  title: { absolute: SITE.title },
  description: SITE.description,
  applicationName: SITE.product,
  alternates: { canonical: "/" },
  robots: { index: true, follow: true },
  openGraph: { type: "website", url: "/", siteName: SITE.organization, title: SITE.title, description: SITE.description, locale: "en_US" },
  twitter: { card: "summary_large_image", title: SITE.title, description: SITE.description },
};

/** Structured data: who publishes the product and what it is. No ratings, prices or reviews, because there are none to report. */
const STRUCTURED_DATA = {
  "@context": "https://schema.org",
  "@graph": [
    { "@type": "Organization", "@id": `${site}/#organization`, name: SITE.organization, url: `${site}/` },
    {
      "@type": "SoftwareApplication",
      "@id": `${site}/#software`,
      name: SITE.product,
      description: SITE.description,
      url: `${site}/`,
      applicationCategory: "BusinessApplication",
      operatingSystem: "Linux, macOS",
      publisher: { "@id": `${site}/#organization` },
    },
  ],
};

export default function ForewardenPage() {
  return (
    <>
      <script type="application/ld+json" dangerouslySetInnerHTML={{ __html: JSON.stringify(STRUCTURED_DATA).replace(/</g, "\\u003c") }} />
      <SiteNav />
      <main id="main" tabIndex={-1} className="outline-none">
        <Hero />
        <section aria-label="Lakehouse Studio in numbers" className="fw-wrap pb-8 md:pb-12">
          <Reveal><Stats /></Reveal>
        </section>
        <Features />
        <Security />
        <HowItWorks />
        <OpenSource />
        <Faq />
        <RequestAccess />
      </main>
      <SiteFooter />
    </>
  );
}
