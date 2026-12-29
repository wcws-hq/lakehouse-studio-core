// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { Plus } from "lucide-react";
import { EyebrowTag, FeatureTile } from "./Features";
import Reveal from "./Reveal";
import { FAQ, OPEN_SOURCE, SECURITY_TILES, STEPS, TRUST_POINTS } from "./content";

const SECURITY_SPANS = ["lg:col-span-4", "lg:col-span-4", "lg:col-span-4", "lg:col-span-7", "lg:col-span-5", "lg:col-span-5", "lg:col-span-7", "lg:col-span-6", "lg:col-span-6"] as const;

export function Security() {
  return (
    <section id="security" aria-labelledby="fw-security-title" className="py-20 md:py-28">
      <div className="fw-wrap">
        <div className="grid grid-cols-1 gap-12 lg:grid-cols-[minmax(0,5fr)_minmax(0,6fr)] lg:gap-16">
          <Reveal className="max-w-[640px]">
            <EyebrowTag>Security and trust</EyebrowTag>
            <h2 id="fw-security-title" className="mt-5 text-[34px] font-semibold leading-[1.1] tracking-[-0.04em] sm:text-[44px]">Built for teams that answer for their data.</h2>
            <p className="mt-4 text-[17px] leading-[1.65] text-[var(--muted)]">Who may do what is decided in one place and enforced by the server. Where the product has limits, the documentation says so.</p>
          </Reveal>
          <Reveal delay={120}>
            <ul className="list-none divide-y divide-[var(--divider)] border-y border-[var(--divider)] p-0">
              {TRUST_POINTS.map((p) => (
                <li key={p.title} className="py-5">
                  <h3 className="text-[17px] font-semibold tracking-[-0.015em] text-[var(--text)]">{p.title}</h3>
                  <p className="mt-1.5 text-[15px] leading-[1.65] text-[var(--muted)]">{p.body}</p>
                </li>
              ))}
            </ul>
          </Reveal>
        </div>
        <ul className="mt-14 grid list-none grid-cols-1 gap-4 p-0 md:grid-cols-2 lg:grid-cols-12 lg:gap-5">
          {SECURITY_TILES.map((tile, i) => (
            <li key={tile.title} className={SECURITY_SPANS[i]}>
              <Reveal delay={(i % 3) * 70} className="h-full"><FeatureTile tile={tile} /></Reveal>
            </li>
          ))}
        </ul>
      </div>
    </section>
  );
}

export function HowItWorks() {
  return (
    <section id="how-it-works" aria-labelledby="fw-how-title" className="py-20 md:py-28">
      <div className="fw-wrap">
        <Reveal className="max-w-[640px]">
          <EyebrowTag>How it works</EyebrowTag>
          <h2 id="fw-how-title" className="mt-5 text-[34px] font-semibold leading-[1.1] tracking-[-0.04em] sm:text-[44px]">Three steps, no surprises.</h2>
        </Reveal>
        <ol className="mt-12 grid list-none grid-cols-1 gap-4 p-0 md:grid-cols-[1fr_1.25fr_1fr] md:gap-5">
          {STEPS.map((s, i) => (
            <li key={s.title}>
              <Reveal delay={i * 90} className="h-full">
                <div className="fw-bezel h-full">
                  <div className="h-full rounded-[20px] border border-[var(--line)] bg-[var(--surface-1)] p-6 shadow-[inset_0_1px_0_rgba(255,255,255,0.05)] md:p-7">
                    <span aria-hidden className="mono text-[13px] tracking-[0.12em] text-[var(--accent-text)]">0{i + 1}</span>
                    <h3 className="mt-4 text-[21px] font-semibold leading-tight tracking-[-0.025em] text-[var(--text)]"><span className="sr-only">Step {i + 1}: </span>{s.title}</h3>
                    <p className="mt-2.5 text-[15px] leading-[1.65] text-[var(--muted)]">{s.body}</p>
                  </div>
                </div>
              </Reveal>
            </li>
          ))}
        </ol>
      </div>
    </section>
  );
}

/** Plain text on purpose: no links, so the page needs nothing outside its own origin. */
export function OpenSource() {
  return (
    <section aria-labelledby="fw-oss-title" className="py-16 md:py-24">
      <div className="fw-wrap">
        <Reveal className="grid grid-cols-1 gap-8 border-t border-[var(--divider)] pt-12 lg:grid-cols-[minmax(0,5fr)_minmax(0,7fr)] lg:gap-16">
          <div>
            <EyebrowTag>Open source inside</EyebrowTag>
            <h2 id="fw-oss-title" className="mt-5 text-[28px] font-semibold leading-[1.15] tracking-[-0.035em] sm:text-[34px]">Built on work we are grateful for.</h2>
            <p className="mt-4 text-[16px] leading-[1.65] text-[var(--muted)]">Lakehouse Studio runs on your own servers and stands on these open source projects. Thank you to the people who build and maintain them.</p>
          </div>
          <ul className="flex list-none flex-wrap content-start gap-2 p-0">
            {OPEN_SOURCE.map((name) => (
              <li key={name} className="rounded-full border border-[var(--line)] bg-[var(--surface-1)] px-4 py-2 text-[14px] leading-5 text-[var(--text)]">{name}</li>
            ))}
          </ul>
        </Reveal>
      </div>
    </section>
  );
}

/** Native details and summary: keyboard and screen reader behavior come with the elements. */
export function Faq() {
  return (
    <section id="faq" aria-labelledby="fw-faq-title" className="py-20 md:py-28">
      <div className="fw-wrap grid grid-cols-1 gap-10 lg:grid-cols-[minmax(0,4fr)_minmax(0,7fr)] lg:gap-16">
        <Reveal>
          <EyebrowTag>Questions</EyebrowTag>
          <h2 id="fw-faq-title" className="mt-5 text-[34px] font-semibold leading-[1.1] tracking-[-0.04em] sm:text-[44px]">Before you ask.</h2>
        </Reveal>
        <Reveal delay={100}>
          <div className="fw-faq divide-y divide-[var(--divider)] border-y border-[var(--divider)]">
            {FAQ.map((item) => (
              <details key={item.q} className="group">
                <summary className="flex min-h-14 items-center justify-between gap-6 rounded-lg py-4 text-left text-[17px] font-medium tracking-[-0.015em] text-[var(--text)]">
                  {item.q}
                  <span aria-hidden className="fw-plus grid size-8 shrink-0 place-items-center rounded-full border border-[var(--line-strong)] text-[var(--muted)]"><Plus size={16} strokeWidth={1.5} /></span>
                </summary>
                <div className="fw-answer"><div><p className="pb-5 pr-12 text-[15px] leading-[1.7] text-[var(--muted)]">{item.a}</p></div></div>
              </details>
            ))}
          </div>
        </Reveal>
      </div>
    </section>
  );
}
